"""adsb.lol und adsb.fi: Community-Netze (ADS-B und MLAT), ohne Account, mit demselben Antwortformat.
Liefert neben der Position auch den Flugzeugtyp (t) und die ADS-B-Kategorie
(A7 = Hubschrauber), die OpenSky nicht hat.

adsb.lol erlaubt seit Dezember 2026 nur noch 500 Abrufe am Tag und Adresse (Header x-ratelimit-limit: 500;w=86400).
Danach übernimmt adsb.fi (main.fetch_states): private, nicht kommerzielle Nutzung mit Quellenangabe, höchstens ein
Abruf pro Sekunde (github.com/adsbfi/opendata).

Mit eigenem Schlüssel (ADSBLOL_KEY, Header x-api-key) sind es mehr: 7200 am Tag für Stationen, die selbst Daten an
adsb.lol liefern, 1000 auf Antrag (adsb.lol/docs, Dezember 2026). adsb.fi bekommt den Schlüssel nie zu sehen. Die Idee
mit dem optionalen Schlüssel stammt aus FlightTracker (github.com/ColinWaddell/its-a-plane-python).

Rate-Limit pro IP: Bei zu vielen Abrufen kommt HTTP 429 (vorher bis zu einige
Sekunden verzögert). Dann Pause, 60 s, bei Wiederholung doppelt, bis 10 min; nennt die Antwort eine
längere Wartezeit (Retry-After), gilt die, höchstens eine Stunde.

Hinter api.adsb.lol stehen mehrere Server (DNS mit kurzer TTL, wechselnde
Reihenfolge). Im Oktober 2026 brauchte einer davon 5 bis 17 s oder antwortete mit
429, die anderen 0,1 s; jeder zwanzigste Abruf lief in den Timeout. Darum nach
kurzem Warten ein zweiter Versuch: aiohttp reicht die Adressen aus seinem DNS-Cache
reihum weiter, der zweite Versuch geht also an einen anderen Server."""

import asyncio
import logging
import math
import time

import aiohttp

from .issues import error_text
from .model import State

log = logging.getLogger("adsblol")

# Bit 1 in dbFlags: militärisch laut Datenbank (readsb, README-json.md). Auf die Idee gebracht haben uns esp32flight
# (github.com/theqkash/esp32flight) und flightwall-mini (github.com/pbarcio/flightwall-mini).
MILITARY = 1
MAX_POS_AGE_S = 30      # ältere Positionen verwerfen
BACKOFF_MIN, BACKOFF_MAX = 60, 600
RETRY_AFTER_MAX = 3600  # länger warten wir nicht, falls sich nur einer der Server verzählt hat
ATTEMPT_TIMEOUTS_S = (5, 8)     # erster Versuch, zweiter an einen anderen Server
RETRY_ON = (TimeoutError, aiohttp.ClientConnectionError)   # 429 nie: das ist die Bremse


class Paused(RuntimeError):
    """In der Pause nach einem 429; kein neuer Fehler."""
FT, KT, FPM = 0.3048, 0.514444, 0.00508


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) else None


def retry_after(value: str | None) -> int:
    """Retry-After in Sekunden, höchstens RETRY_AFTER_MAX; 0 ohne Angabe oder als Datum (schickt adsb.lol nicht)."""
    value = (value or "").strip()
    return min(RETRY_AFTER_MAX, int(value)) if value.isascii() and value.isdigit() else 0


def parse(ac: dict) -> State | None:
    """Ein Eintrag aus "ac" -> State, oder None ohne aktuelle Position."""
    lat, lon = _num(ac.get("lat")), _num(ac.get("lon"))
    if lat is None or lon is None or (_num(ac.get("seen_pos")) or 0) > MAX_POS_AGE_S:
        return None
    baro = ac.get("alt_baro")
    vrate = _num(ac.get("baro_rate"))
    if vrate is None:
        vrate = _num(ac.get("geom_rate"))
    track = _num(ac.get("track"))
    if track is None:
        track = _num(ac.get("true_heading"))
    gs, geom = _num(ac.get("gs")), _num(ac.get("alt_geom"))
    return State(
        icao24=str(ac.get("hex", "")).lower().lstrip("~"),
        callsign=str(ac.get("flight") or "").strip().upper(),
        lon=lon, lat=lat,
        baro_alt_m=_num(baro) * FT if _num(baro) is not None else None,
        on_ground=baro == "ground",
        velocity_ms=gs * KT if gs is not None else None,
        track_deg=track,
        vrate_ms=vrate * FPM if vrate is not None else None,
        geo_alt_m=geom * FT if geom is not None else None,
        actype=str(ac.get("t") or "").upper(),
        category=str(ac.get("category") or "").upper(),
        squawk=str(ac.get("squawk") or ""),
        registration=str(ac.get("r") or "").strip().upper(),
        military=isinstance(ac.get("dbFlags"), int) and bool(ac["dbFlags"] & MILITARY),
    )


class AdsbLol:
    KEY, NAME = "adsblol", "adsb.lol"
    URL = "https://api.adsb.lol/v2/point/{lat:.4f}/{lon:.4f}/{nm}"
    MIN_GAP_S = 0.0         # Mindestabstand zweier Abrufe

    def __init__(self, session: aiohttp.ClientSession, key: str = ""):
        self.session = session
        self.headers = {"x-api-key": key} if key else {}
        self.last_ok: float = 0
        self.last_error: str | None = None
        self.backoff_until: float = 0
        self._backoff = 0
        self._last_get = -math.inf

    async def fetch(self, lat: float, lon: float, radius_km: float) -> list[State]:
        """Flugzeuge im Umkreis. Hängt der erste Versuch, ein zweiter (siehe oben).
        Wirft bei Fehlern, damit der Aufrufer auf OpenSky ausweichen kann."""
        wait = self.backoff_until - time.time()
        if wait > 0:
            raise Paused(f"Pause nach Rate-Limit, noch {wait:.0f} s")
        nm = max(1, min(250, math.ceil(radius_km / 1.852)))
        url = self.URL.format(lat=lat, lon=lon, nm=nm)
        for attempt, limit in enumerate(ATTEMPT_TIMEOUTS_S, 1):
            try:
                j = await self._get(url, limit)
                break
            except Exception as e:
                self.last_error = error_text(e)
                if attempt == len(ATTEMPT_TIMEOUTS_S) or not isinstance(e, RETRY_ON):
                    raise
                log.info("%s: %s, zweiter Versuch", self.NAME, self.last_error)
        if not isinstance(j, dict):                 # 200 ohne Inhalt: kein Erfolg
            self.last_error = "leere Antwort"
            raise RuntimeError(self.last_error)
        states = [s for s in (parse(ac) for ac in j.get("ac") or []) if s is not None]
        self.last_ok = time.time()
        self.last_error = None
        self._backoff = 0
        return states

    async def _get(self, url: str, limit: float) -> dict:
        now = time.monotonic()
        # Den Platz vor dem Warten belegen: Zwei Abrufe zugleich (Positionen, fetch_hex) gingen sonst zusammen los
        self._last_get = max(now, self._last_get + self.MIN_GAP_S)
        if self._last_get > now:
            await asyncio.sleep(self._last_get - now)
        # mit Schlüssel keiner Umleitung folgen: aiohttp schickte ihn auch an einen fremden Server
        extra = {"headers": self.headers, "allow_redirects": False} if self.headers else {}
        async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=limit), **extra) as r:
            if r.status == 429:
                self._backoff = min(BACKOFF_MAX, max(BACKOFF_MIN, self._backoff * 2))
                pause = max(self._backoff, retry_after(r.headers.get("Retry-After")))
                self.backoff_until = time.time() + pause
                raise RuntimeError(f"HTTP 429, Pause {pause} s")
            if r.status >= 300:
                raise RuntimeError(f"HTTP {r.status}")
            return await r.json(content_type=None)


class AdsbFi(AdsbLol):
    KEY, NAME = "adsbfi", "adsb.fi"
    URL = "https://opendata.adsb.fi/api/v3/lat/{lat:.4f}/lon/{lon:.4f}/dist/{nm}"
    HEX_URL = "https://opendata.adsb.fi/api/v2/icao/{}"
    MIN_GAP_S = 1.1

    async def fetch_hex(self, icaos: list[str]) -> list[State]:
        """Bestimmte Flugzeuge, wo auch immer sie sind, in einer Anfrage (landings.py). Unbekannte und solche ohne
        Empfang fehlen. Ein 429 bremst auch fetch, sonst bleibt dessen Zustand (last_ok, last_error) unberührt."""
        wait = self.backoff_until - time.time()
        if wait > 0:
            raise Paused(f"Pause nach Rate-Limit, noch {wait:.0f} s")
        j = await self._get(self.HEX_URL.format(",".join(icaos)), ATTEMPT_TIMEOUTS_S[-1])
        if not isinstance(j, dict) or not isinstance(j.get("ac"), list):
            raise RuntimeError("Antwort ohne Flugzeugliste")
        return [s for s in (parse(ac) for ac in j["ac"]) if s is not None]

"""Routen aus den offenen Streckenlisten von Virtual Radar Server (vradarserver/standing-data, CC0), je
Betreiber eine CSV-Datei auf GitHub, jede Nacht neu gebaut.

Aktueller als adsbdb, das Callsigns für wechselnde Strecken weiterverwendet. OpenSky taugt dafür nicht, dessen
Routendienst ist seit 2023 nicht mehr gepflegt. Bis Dezember 2026 kamen die Routen von adsb.im. Laut mehreren
anderen Projekten nimmt der Dienst seit Oktober 2026 fremde Programme nur noch über http an, mit Kontaktadresse im
User-Agent und höchstens einer Anfrage alle 30 s, sonst HTTP 403. Die Dateien brauchen nichts davon.

    GET routes/schema-01/E/EWG-all.csv       bis 10 000 Strecken alles in einer Datei
    GET routes/schema-01/E/EZY-1.csv         sonst je erster Ziffer der Flugnummer eine
    Callsign,Code,Number,AirlineCode,AirportCodes
    EWG9SK,EWG,9SK,EWG,EDDB-LFMN-EDDB

Eine Datei (höchstens etwa 250 kB) bleibt einen Tag im Speicher, danach fragt der Server mit ihrem ETag nach. Die
Stationen je Callsign liegen einen Tag im Zwischenspeicher, ein Neustart lädt also kaum etwas neu.

Manche Callsigns fliegen mehrere Teilstrecken, auch hin und zurück: EWG9SK ist
BER-NCE-BER. Welche Teilstrecke gerade dran ist, entscheidet current_leg bei
jedem Abruf neu aus der Position, nicht einmal am Tag: Beim ersten Abruf
rollt das Flugzeug vielleicht noch. Ob sie zur Position passt, prüft build.py (airlines.route_plausible)."""

import asyncio
import logging
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise
from typing import NamedTuple

import aiohttp

from .cache import Cache
from .data import Airport
from .geo import angle_diff, bearing_deg, haversine_km
from .issues import Issues, error_text
from .model import State

log = logging.getLogger("routes")

URL = "https://raw.githubusercontent.com/vradarserver/standing-data/main/routes/schema-01/{first}/{name}.csv"
TTL = 24 * 3600
RETRY_S = 10 * 60      # nach einem Fehler: so lange nicht noch einmal nach derselben Datei fragen
PAUSE_S = 60           # GitHub antwortet nicht: so lange nach gar keiner Datei, sonst hinge jeder Abruf
GONE_S = 3 * 24 * 3600  # eine Datei, die es gab, muss so lange fehlen, bis ihr Inhalt nicht mehr gilt
ALL_MISSING = 12       # fehlen so viele und gibt es keine, ist wohl die Adresse veraltet, nicht der Betreiber unbekannt
MAX_FILES = 80         # so viele Dateien bleiben im Speicher, die am längsten nicht gebrauchte weicht
MAX_BYTES = 4_000_000  # größer ist keine; schützt den Speicher, falls doch etwas anderes kommt
CALLSIGN_RE = re.compile(r"([A-Z]{3})(\d[A-Z0-9]*)")
SAME_LEG_KM = 50       # Teilstrecken, deren Umweg sich so wenig unterscheidet, liegen gleich gut
NEAR_KM = 60           # so nah am Flughafen und tief: Steigen heißt Start dort, Sinken Landung
LOW_M = 3000


class Stop(NamedTuple):
    iata: str
    lat: float
    lon: float


def normalize(callsign: str) -> tuple[str, str] | None:
    """(Betreiber, Nummer), wie die Listen sie führen: ohne führende Nullen, aber nie ohne Ziffer am Anfang
    (EZY0001 -> 1, EZY00AB -> 0AB). None, wenn es kein Airline-Callsign ist."""
    m = CALLSIGN_RE.fullmatch(callsign or "")
    if m is None:
        return None
    code, number = m.groups()
    number = number.lstrip("0")
    return code, number if number[:1].isdigit() else "0" + number


def stops_of(codes: str, airports: dict[str, Airport]) -> list[Stop]:
    """"EDDB-LFMN-EDDB" -> Stationen der Reihe nach. Leer, wenn ein Flughafen fehlt: Ohne ihn stimmten die
    Teilstrecken nicht. Das trifft vor allem veraltete Einträge, etwa die mit Tegel."""
    found = [airports.get(c) for c in codes.strip().split("-")]
    if len(found) < 2 or None in found:
        return []
    return [Stop(a.iata, a.lat, a.lon) for a in found]


def current_leg(stops: list[Stop], s: State, home: str = "", hint: str | None = None) -> tuple[Stop, Stop] | None:
    """Die Teilstrecke, auf der das Flugzeug gerade ist: die mit dem kleinsten Umweg
    über seine Position. Liegen mehrere gleich gut (hin und zurück auf derselben
    Strecke, oder kurz vor oder nach einer Zwischenlandung), entscheidet die Richtung:
    hint ("arr" landet am Heimatflughafen home, "dep" ist dort gestartet, aus
    airport.Recent); sonst tief in Flughafennähe Steigen (Start dort) oder Sinken
    (Landung dort); unterwegs der Kurs. Am Boden oder im Horizontalflug in
    Flughafennähe ohne hint: None, lieber keine Route als eine falsche."""
    legs = list(pairwise(stops))
    if not legs:
        return None

    def detour(leg: tuple[Stop, Stop]) -> float:
        o, d = leg
        return (haversine_km(o.lat, o.lon, s.lat, s.lon) + haversine_km(s.lat, s.lon, d.lat, d.lon)
                - haversine_km(o.lat, o.lon, d.lat, d.lon))

    def near(stop: Stop) -> bool:
        return haversine_km(s.lat, s.lon, stop.lat, stop.lon) <= NEAR_KM

    best = min(detour(leg) for leg in legs)
    same = [leg for leg in legs if detour(leg) <= best + SAME_LEG_KM]
    if len(same) == 1:
        return same[0]
    if hint and home:
        known = [(o, d) for o, d in same if (d if hint == "arr" else o).iata == home]
        if len(known) == 1:
            return known[0]
    if s.on_ground:
        return None
    if s.alt_m is not None and s.alt_m < LOW_M and any(near(stop) for leg in same for stop in leg):
        vr = s.vrate_ms or 0.0
        if vr > 1.0:
            return next(((o, d) for o, d in same if near(o)), None)
        if vr < -1.0:
            return next(((o, d) for o, d in same if near(d)), None)
        return None
    if s.track_deg is not None:
        return min(same, key=lambda leg: angle_diff(s.track_deg, bearing_deg(s.lat, s.lon, leg[1].lat, leg[1].lon)))
    return None


def leg_route(stops: list[Stop], s: State, home: str = "", hint: str | None = None) -> dict:
    """Die aktuelle Teilstrecke als Route wie bei adsbdb, {} wenn nicht zu entscheiden."""
    leg = current_leg(stops, s, home, hint)
    if leg is None or leg[0].iata == leg[1].iata:
        return {}
    o, d = leg
    return {"origin": o.iata, "dest": d.iata, "origin_pos": [o.lat, o.lon], "dest_pos": [d.lat, d.lon]}


@dataclass
class _File:
    data: bytes = b""       # leer: diese Datei gibt es nicht
    etag: str = ""
    until: float = 0.0      # so lange gilt sie ohne Nachfrage
    ok: bool = False        # schon einmal geladen (auch: gibt es nicht)
    gone: float = 0.0       # seit wann der Server eine Datei nicht mehr findet, die es gab


class RouteFiles:
    def __init__(self, session: aiohttp.ClientSession, cache: Cache, airports: Iterable[Airport],
                 issues: Issues | None = None):
        self.session = session
        self.cache = cache
        self.airports = {a.icao: a for a in airports if a.icao}
        self.issues = issues
        self.last_error: str | None = None
        self._pause_until = 0.0
        self._files: dict[str, _File] = {}      # Dateiname -> Inhalt, zuletzt gebraucht am Ende

    async def routes(self, states: list[State]) -> dict[str, list[Stop]]:
        """{callsign: Stationen, leer wenn unbekannt} für die Flugzeuge. Fehler: Flug
        fehlt im Ergebnis und wird später wieder gefragt."""
        out: dict[str, list[Stop]] = {}
        ask: dict[str, tuple[str, str]] = {}
        for s in states:
            hit = self.cache.get(f"stops:{s.callsign}") if s.callsign else None
            if hit is not None:
                out[s.callsign] = [Stop(*x) for x in hit]
            elif key := normalize(s.callsign):
                ask[s.callsign] = key
        if not ask:
            return out
        codes = sorted({code for code, _ in ask.values()})
        await asyncio.gather(*(self._load(f"{code}-all") for code in codes))
        # Betreiber mit mehr als 10 000 Strecken haben statt der einen Datei je erster Ziffer eine
        split = sorted({f"{code}-{number[0]}" for code, number in ask.values() if self._missing(f"{code}-all")})
        await asyncio.gather(*(self._load(name) for name in split))
        if len(self._files) >= ALL_MISSING and not any(f.data or not f.ok for f in self._files.values()):
            self._failed("Streckenlisten", f"keine von {len(self._files)} gefunden, Adresse veraltet?")
            for f in self._files.values():
                f.ok, f.until = False, time.time() + RETRY_S
        for cs, (code, number) in ask.items():
            f = self._files.get(f"{code}-{number[0]}" if self._missing(f"{code}-all") else f"{code}-all")
            if f is None or not f.ok:
                continue
            stops = stops_of(_find(f.data, code + number), self.airports)
            self.cache.set(f"stops:{cs}", [list(x) for x in stops], TTL)
            out[cs] = stops
        while len(self._files) > MAX_FILES:
            del self._files[next(iter(self._files))]
        return out

    def _missing(self, name: str) -> bool:
        """Sicher, dass es die Datei nicht gibt (404), nicht nur gerade nicht erreichbar."""
        f = self._files.get(name)
        return f is not None and f.ok and not f.data

    async def _load(self, name: str) -> None:
        """Die Datei holen oder auffrischen, wenn sie älter als einen Tag ist. Scheitert es, gilt die alte weiter."""
        f = self._files.pop(name, None) or _File()
        self._files[name] = f                   # ans Ende: zuletzt gebraucht
        now = time.time()
        if now < max(f.until, self._pause_until):
            return
        f.until = now + RETRY_S                 # gilt auch, falls der Abruf scheitert
        try:
            async with self.session.get(URL.format(first=name[0], name=name),
                                        headers={"If-None-Match": f.etag} if f.etag else {},
                                        timeout=aiohttp.ClientTimeout(total=10)) as r:
                if r.status == 404:
                    f.gone = f.gone or now
                    if f.data and now - f.gone < GONE_S:
                        raise RuntimeError(f"{name}.csv fehlt auf einmal, der alte Stand gilt weiter")
                    f.data, f.etag = b"", ""
                elif r.status == 200:
                    if (r.content_length or 0) > MAX_BYTES:
                        raise RuntimeError(f"{name}.csv ist zu groß")
                    data = await r.read()
                    if not data.removeprefix(b"\xef\xbb\xbf").startswith(b"Callsign,"):
                        raise RuntimeError(f"{name}.csv ist keine Streckenliste")
                    f.data, f.etag, f.gone = data, r.headers.get("ETag", ""), 0.0
                elif r.status == 304:
                    f.gone = 0.0
                else:
                    if r.status == 429 or r.status >= 500:
                        self._pause_until = now + PAUSE_S
                    raise RuntimeError(f"HTTP {r.status}")
            f.ok, f.until = True, time.time() + TTL
            self.last_error = None
        except Exception as e:
            if isinstance(e, TimeoutError | aiohttp.ClientConnectionError):
                self._pause_until = time.time() + PAUSE_S
            self._failed(name, error_text(e))

    def _failed(self, name: str, error: str) -> None:
        self.last_error = error
        log.warning("%s: %s", name, error)
        if self.issues is not None:
            self.issues.source_error("routes", error)


def _find(data: bytes, callsign: str) -> str:
    """Die Flughäfen (AirportCodes, fünfte Spalte) der Zeile eines Callsigns, "" wenn es fehlt."""
    start = data.find(b"\n" + callsign.encode() + b",")
    if start < 0:
        return ""
    cols = data[start + 1:].split(b"\n", 1)[0].decode("utf-8", "replace").replace('"', "").strip().split(",")
    return cols[4] if len(cols) > 4 else ""

"""Abflughafen aus der Flugspur, wenn keine Routendatenbank den Flug kennt.

EJU9047 (easyJet Orly-Berlin) stand bei adsbdb als Basel-Toulouse, adsb.im
kannte ihn nicht. Die OpenSky-Spur des laufenden Flugs (/tracks/all, time=0)
begann aber am Boden, 1 km neben der Piste von Orly: ORY.

Der erste Spurpunkt zählt nur als Start, wenn er tief liegt (MAX_START_ALT_M);
höher hat OpenSky den Flug erst unterwegs erfasst und der Start bleibt
unbekannt. Flughafen: der nächste mit Linienverkehr aus data/airports.json
(OurAirports, gemeinfrei) im Umkreis von MAX_AIRPORT_KM. Ziel kennt die Spur
nicht; bei Landungen am eigenen Platz ergänzt es das Modell.

Nur für gezeigte Flüge ohne Route abfragen, das Ergebnis bleibt pro Flug im
Cache: ein paar Abrufe am Tag."""

import logging
from collections.abc import Awaitable, Callable

import aiohttp

from .cache import Cache
from .data import Airport
from .geo import haversine_km
from .issues import Issues, error_text
from .pause import Pause

log = logging.getLogger("origins")

TRACK_URL = "https://opensky-network.org/api/tracks/all"
MAX_START_ALT_M = 1000
MAX_AIRPORT_KM = 8
TTL = 3 * 3600          # Flug dauert selten länger, und die Spur ändert ihren Anfang nicht
NEG_TTL = 15 * 60       # keine Spur: später vielleicht doch


def nearest_airport(airports: list[Airport], lat: float, lon: float,
                    max_km: float = MAX_AIRPORT_KM) -> Airport | None:
    best, best_d = None, max_km
    for ap in airports:
        if abs(ap.lat - lat) > 0.2:         # grob vorfiltern, ~22 km
            continue
        d = haversine_km(lat, lon, ap.lat, ap.lon)
        if d <= best_d:
            best, best_d = ap, d
    return best


def track_start(track: dict, callsign: str) -> tuple[float, float] | None:
    """Startpunkt aus der Spur: erster Punkt, wenn tief genug und die Spur zu
    diesem Callsign gehört (sonst ist es ein anderer Flug desselben Flugzeugs)."""
    path = track.get("path") or []
    if not path or (track.get("callsign") or "").strip().upper() != callsign:
        return None
    _, lat, lon, alt = path[0][:4]
    if lat is None or lon is None or alt is None or alt > MAX_START_ALT_M:
        return None
    return float(lat), float(lon)


class Origins:
    def __init__(self, session: aiohttp.ClientSession, cache: Cache, airports: list[Airport],
                 issues: Issues | None = None, auth: Callable[[], Awaitable[dict]] | None = None):
        """auth: liefert die Header für OpenSky (mit Zugangsdaten mehr Abrufe), sonst anonym."""
        self.session = session
        self.cache = cache
        self.airports = airports
        self.issues = issues
        self.auth = auth
        self.last_error: str | None = None
        self.pause = Pause()

    async def origin(self, icao24: str, callsign: str) -> dict:
        """{"origin": "ORY", "origin_pos": [lat, lon]} oder {}."""
        if not (self.airports and icao24 and callsign):
            return {}
        key = f"trk:{icao24}:{callsign}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        if self.pause.active(icao24):
            return {}
        try:
            headers = await self.auth() if self.auth else {}
            async with self.session.get(TRACK_URL, params={"icao24": icao24, "time": "0"}, headers=headers,
                                        timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status == 429:
                    wait = r.headers.get("X-Rate-Limit-Retry-After-Seconds", "")
                    self.pause.rest(min(24 * 3600, int(wait)) if wait.isascii() and wait.isdigit() else 0)
                elif r.status >= 500:
                    self.pause.failed(icao24)
                elif r.status >= 400:
                    self.pause.worked()
                if r.status == 404:
                    self.cache.set(key, {}, NEG_TTL)
                    return {}
                if r.status >= 400:
                    raise RuntimeError(f"HTTP {r.status}")
                track = await r.json(content_type=None)
                self.pause.worked()
            self.last_error = None
        except Exception as e:
            if isinstance(e, TimeoutError | aiohttp.ClientConnectionError | aiohttp.ClientPayloadError):
                self.pause.failed(icao24)
            self.last_error = error_text(e)
            log.warning("OpenSky-Spur %s: %s", callsign, self.last_error)
            if self.issues is not None:
                self.issues.source_error("opensky_track", self.last_error)
            return {}
        try:
            start = track_start(track, callsign)
        except (AttributeError, IndexError, TypeError, ValueError) as e:     # leere oder verstümmelte Antwort
            log.warning("OpenSky-Spur %s unlesbar: %r", callsign, e)
            start = None
        ap = nearest_airport(self.airports, *start) if start else None
        out = {"origin": ap.iata, "origin_pos": [ap.lat, ap.lon]} if ap else {}
        self.cache.set(key, out, TTL if out else NEG_TTL)
        if out:
            log.info("Abflughafen aus der Spur: %s %s", callsign, ap.iata)
        return out

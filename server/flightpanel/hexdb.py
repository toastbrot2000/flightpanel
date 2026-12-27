"""hexdb.io, kostenlos und ohne Account: Route zum Callsign, als dritte Quelle. Gefragt wird nur, wenn weder die
Streckenlisten (routes.py) noch adsbdb eine Route haben, die zur Position passt. Antwort {"flight": "BAW225",
"route": "EGLL-KMSY", "updatetime": …}, die Flughäfen als ICAO-Codes. Im Cache einen Tag (cache.py).

Auf die Quelle gebracht hat uns FlightTracker (github.com/ColinWaddell/FlightTracker). Eine Messung
(github.com/StrausbergAutomationWorks/adsb-route-accuracy) sah sie in Europa gleichauf mit adsbdb, aber mit
anderen Lücken."""

import logging

import aiohttp

from .cache import Cache
from .data import Airport
from .issues import Issues, error_text
from .pause import Pause
from .routes import Stop, normalize, stops_of

log = logging.getLogger("hexdb")

URL = "https://hexdb.io/api/v1/route/icao/{callsign}"
TTL = 24 * 3600


class HexDb:
    def __init__(self, session: aiohttp.ClientSession, cache: Cache, airports: list[Airport],
                 issues: Issues | None = None):
        self.session = session
        self.cache = cache
        self.airports = {a.icao: a for a in airports if a.icao}
        self.issues = issues
        self.last_error: str | None = None
        self.pause = Pause()

    async def stops(self, callsign: str) -> list[Stop]:
        """Die Stationen der Reihe nach, leer wenn unbekannt oder die Quelle nicht antwortet."""
        if normalize(callsign) is None:
            return []
        key = f"hexdb:{callsign}"
        hit = self.cache.get(key)
        if hit is not None:
            return [Stop(*x) for x in hit]
        if self.pause.active(callsign):
            return []
        try:
            async with self.session.get(URL.format(callsign=callsign), timeout=aiohttp.ClientTimeout(total=6)) as r:
                if r.status == 429:
                    self.pause.rest()
                elif r.status >= 500:
                    self.pause.failed(callsign)
                elif r.status >= 400:
                    self.pause.worked()
                if r.status == 404:
                    route = ""
                elif r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}")
                else:
                    j = await r.json(content_type=None)
                    self.pause.worked()
                    route = j.get("route") if isinstance(j, dict) else ""
            self.last_error = None
        except Exception as e:
            if isinstance(e, TimeoutError | aiohttp.ClientConnectionError | aiohttp.ClientPayloadError):
                self.pause.failed(callsign)
            self.last_error = error_text(e)
            log.warning("hexdb %s: %s", callsign, self.last_error)
            if self.issues is not None:
                self.issues.source_error("hexdb", self.last_error)
            return []
        stops = stops_of(route, self.airports) if isinstance(route, str) else []
        self.cache.set(key, [list(x) for x in stops], TTL)
        return stops

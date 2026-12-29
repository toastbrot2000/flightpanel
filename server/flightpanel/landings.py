"""Wo ein Flug ohne passende Route wirklich landet. Sammelt nur (LEARN_ROUTES=1): Kein Panel zeigt etwas davon.

Kennt keine Streckenliste einen gezeigten Flug, oder passt ihre Route nicht zur Position, merkt sich build.py ihn
(Gap). Dieses Modul fragt adsb.fi dann alle ASK_S nach genau diesen Flugzeugen, bis sie irgendwo gelandet sind, und
schreibt Start und Ziel in die Datenbank (Tabelle landings). GET /landings zeigt, wie viele "?" sich so lösen ließen
und welche Flugnummern an mehreren Tagen dieselbe Strecke flogen; erst das taugt als Route.

Als Landung zählt:
  ground   am Boden, höchstens AIRPORT_KM neben einem Flughafen aus data/airports.json
  low      kein Empfang mehr, zuletzt im Sinkflug unter LOW_M über dem einzigen Flughafen im Umkreis von LOW_KM. Kleine
           Plätze haben oft keinen Empfänger, der bis zum Boden reicht; das ist eine Schätzung und steht so dabei.
Den Start weiß das Modul nicht selbst: Er ist der eigene Flughafen (home) oder kommt aus der OpenSky-Spur (track,
origins.py), sonst bleibt er leer. origin_by hält das fest, denn Daten von OpenSky dürfen nicht weitergegeben werden.

Warum adsb.fi und nicht die Flugliste von OpenSky (/flights/aircraft), die Start und Ziel fertig liefert: Deren
Nutzungsbedingungen (Dezember 2026) verlangen für den Einsatz in einem laufenden Dienst eine schriftliche Erlaubnis,
auch ohne Gewinnabsicht. adsb.fi erlaubt private, nicht kommerzielle Nutzung mit Quellenangabe, höchstens eine Anfrage
pro Sekunde; alle offenen Flüge gehen in eine."""

import logging
import time
from collections import defaultdict
from dataclasses import asdict, dataclass

from .adsblol import AdsbFi, Paused
from .data import Airport
from .db import Db
from .geo import haversine_km
from .issues import error_text
from .model import State
from .origins import nearest_airport

log = logging.getLogger("landings")

ASK_S = 120                 # so oft nach den offenen Flügen fragen; am Boden senden sie meist länger als das
MAX_OPEN = 40               # so viele Flüge zugleich, mehr werden nicht angenommen
LOW_KM, LOW_M = 15, 1000    # "low": so nah am Flughafen, so tief über ihm
GONE_S = 45 * 60            # so lange ohne Empfang nach dem Sinkflug: gelandet
GAP_S = 30 * 60             # war es länger weg und steht nun am Boden: vielleicht schon nach einem anderen Flug
GIVE_UP_S = 20 * 3600       # länger fliegt niemand
AGAIN_S = 30 * 60           # so lange nach dem Ende denselben Flug nicht noch einmal aufnehmen
KEEP_DAYS = 180
CONFIRM_DAYS = 2            # an so vielen Tagen dieselbe Strecke: bestätigt
STATE_KEY = "landings_open"


@dataclass
class Gap:
    """Ein gezeigter Flug ohne passende Route aus den Listen (build.py)."""
    callsign: str
    origin: str = ""        # IATA, soweit bekannt
    origin_by: str = ""     # home (hier gestartet) | track (OpenSky-Spur)
    listed: str = ""        # die Route aus den Listen, die nicht zur Position passte, "LIS-MAD"


@dataclass
class _Open:
    callsign: str
    since: float
    origin: str = ""
    origin_by: str = ""
    listed: str = ""
    seen: float = 0.0       # zuletzt in der Luft empfangen
    low: str = ""           # sank dabei tief über diesem Flughafen


class Landings:
    def __init__(self, db: Db, source: AdsbFi, airports: list[Airport]):
        self.db = db
        self.source = source
        self.airports = airports
        self.last_error: str | None = None
        self.last_ok = 0.0
        self._done: dict[tuple[str, str], float] = {}       # (icao24, callsign) -> wann abgeschlossen
        self.open: dict[str, _Open] = {}
        self._saved: dict | None = None
        try:
            self.open = {icao: _Open(**o) for icao, o in db.state_get(STATE_KEY, {}).items()}
        except (AttributeError, TypeError, ValueError) as e:        # andere Fassung oder von Hand verändert
            log.warning("Offene Flüge nicht lesbar, beginne leer: %s", e)

    # ------------------------------------------------------- Flüge aufnehmen --
    def watch(self, gaps: dict[str, Gap], now: float) -> None:
        """Die Flüge ohne Route aus einem Abruf, {icao24: Gap}."""
        for icao, g in gaps.items():
            o = self.open.get(icao)
            if o is not None and o.callsign != g.callsign:      # fliegt schon den nächsten Flug
                self._finish(icao, now)
                o = None
            if o is None:
                if len(self.open) >= MAX_OPEN or now - self._done.get((icao, g.callsign), 0.0) < AGAIN_S:
                    continue
                o = self.open[icao] = _Open(g.callsign, now, seen=now)
            if g.origin and not o.origin:                       # die Spur kommt mitunter erst später
                o.origin, o.origin_by = g.origin, g.origin_by
            o.listed = o.listed or g.listed

    # ------------------------------------------------------------ Verfolgen --
    async def ask(self, now: float) -> None:
        """Eine Anfrage für alle offenen Flüge. Scheitert sie, bleibt alles, wie es ist, bis zur nächsten."""
        if not self.open:
            return
        try:
            states = {s.icao24: s for s in await self.source.fetch_hex(sorted(self.open))}
        except Paused:
            return
        except Exception as e:
            self.last_error = error_text(e)
            log.warning("adsb.fi: %s", self.last_error)
            return
        self.last_error, self.last_ok = None, now
        for icao in list(self.open):
            self._follow(icao, states.get(icao), now)

    def _follow(self, icao: str, s: State | None, now: float) -> None:
        o = self.open[icao]
        if now - o.since > GIVE_UP_S:
            self._finish(icao, now)
        elif s is None:
            if o.low and now - o.seen > GONE_S:
                self._finish(icao, now)
        elif s.on_ground:
            # Das Callsign zählt hier nicht: Nach der Landung stellen manche schon das nächste ein
            if now - o.seen > GAP_S:
                self._finish(icao, now)
                return
            ap = nearest_airport(self.airports, s.lat, s.lon)
            self._finish(icao, now, ap.iata if ap else "", "ground")
        elif s.callsign not in ("", o.callsign):        # in der Luft unter anderem Callsign: die Landung verpasst
            self._finish(icao, now)
        else:
            o.seen, o.low = now, self._low_over(s)

    def _low_over(self, s: State) -> str:
        """Der Flughafen, über dem das Flugzeug gerade tief sinkt, wenn nur einer in Frage kommt."""
        if s.alt_m is None or (s.vrate_ms or 0.0) >= -1.0:
            return ""
        near = [a for a in self.airports
                if abs(a.lat - s.lat) < 0.2 and haversine_km(s.lat, s.lon, a.lat, a.lon) <= LOW_KM]
        return near[0].iata if len(near) == 1 and s.alt_m - (near[0].elev_m or 0.0) < LOW_M else ""

    def _finish(self, icao: str, now: float, dest: str = "", how: str = "") -> None:
        """Den Flug abschließen. Ohne dest gilt der Flughafen, über dem er zuletzt tief sank. Bleibt das Ziel offen
        oder ist es der Start (Rundflug, oder die Zwischenlandung verpasst), steht er ohne Ziel in der Tabelle."""
        o = self.open.pop(icao)
        self._done = {k: t for k, t in self._done.items() if now - t < AGAIN_S} | {(icao, o.callsign): now}
        if not dest and o.low:
            dest, how = o.low, "low"
        if not dest or dest == o.origin:
            dest = how = ""
        self.db.execute("INSERT OR REPLACE INTO landings (callsign, since, day, origin, origin_by, dest, how, listed) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (o.callsign, o.since, time.strftime("%Y-%m-%d", time.localtime(o.since)), o.origin,
                         o.origin_by, dest, how, o.listed))
        self.save()         # sofort: sonst stünde der Flug nach einem Absturz wieder als offen da
        log.info("%s: %s-%s (%s)", o.callsign, o.origin or "?", dest or "?", how or "offen geblieben")

    # -------------------------------------------------- Speichern, Auswerten --
    def save(self) -> None:
        now_open = {icao: asdict(o) for icao, o in self.open.items()}
        if now_open != self._saved:
            self.db.state_set(STATE_KEY, now_open)
            self.db.after_commit(lambda: setattr(self, "_saved", now_open))

    def forget(self, now: float) -> int:
        """Nachts (main.App.dream): Altes löschen."""
        return self.db.execute("DELETE FROM landings WHERE since < ?", (now - KEEP_DAYS * 24 * 3600,)).rowcount

    def report(self) -> dict:
        """Für GET /landings: Zählung, dann je Flugnummer die beobachteten Strecken mit ihren Tagen. confirmed: Start
        und Ziel bekannt und an CONFIRM_DAYS Tagen gleich, an keinem anders (ein unbekannter Start
        widerspricht nicht). shareable: ohne Daten von OpenSky."""
        rows = self.db.query("SELECT * FROM landings ORDER BY callsign, since")
        flights: dict[str, dict[tuple[str, str], list]] = defaultdict(lambda: defaultdict(list))
        for r in rows:
            if r["dest"]:
                flights[r["callsign"]][r["origin"], r["dest"]].append(r)
        routes = []
        for cs, found in flights.items():
            for (origin, dest), seen in found.items():
                days = sorted({r["day"] for r in seen})
                conflict = any(d != dest or o not in ("", origin) for o, d in found)
                routes.append({"callsign": cs, "origin": origin, "dest": dest, "days": days,
                               "how": sorted({r["how"] for r in seen}),
                               "listed": next((r["listed"] for r in reversed(seen) if r["listed"]), ""),
                               "confirmed": bool(origin) and len(days) >= CONFIRM_DAYS and not conflict,
                               "shareable": bool(origin) and all(r["origin_by"] != "track" for r in seen)})
        routes.sort(key=lambda r: (not r["confirmed"], -len(r["days"]), r["callsign"]))
        return {"since": min((r["day"] for r in rows), default=None),
                "flights": len(rows),
                "dest_found": sum(1 for r in rows if r["dest"]),
                "origin_and_dest": sum(1 for r in rows if r["dest"] and r["origin"]),
                "confirmed": sum(1 for r in routes if r["confirmed"]),
                "open": sorted(o.callsign for o in self.open.values()),
                "last_error": self.last_error,
                "source": "adsb.fi (https://adsb.fi)",
                "routes": routes}

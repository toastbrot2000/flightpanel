"""Bei jedem Abruf aus den Rohdaten das Display-Modell bauen.

1. Routen: die offenen Streckenlisten zuerst (routes.py, aktueller), dann adsbdb (auch
   Airline-Namen und -Codes). Routen, die nicht zur Position passen, fliegen raus;
   ohne Route kommt der Abflughafen aus der Flugspur (origins.py).
2. Kandidaten: in der Luft, im Radius, unter MAX_ALT_M, mit Sichtbarkeit (view.py).
3. Reihenfolge: Sichtbares vor dem Rest; dann Airlines, die hier landen oder starten,
   Privatflieger (auch Hubschrauber, Polizei, Militär), die das tun, Airline-Überflüge,
   Privat-Überflüge; darin die kürzeste Sichtlinie. Die ersten MAX_FLIGHTS werden
   gezeigt, Landende in Landefolge.
4. Für den Leerlauf: Landerichtung, Landefolge, Abflüge, wer als nächstes ins
   Sichtfeld kommt, Notfall-Squawks und alle Flugzeuge im Radius (nearby)."""

import logging

from .aircraft import aircraft_class, describe, registration
from .airlines import (
    AIRLINER_CATEGORIES,
    callsign_airline,
    flying_away,
    is_airline,
    note_operator,
    route_plausible,
    short_airline,
    unknown_military,
)
from .airport import (
    APPROACH_AREA_KM,
    DEP_AIR_KM,
    DEP_GROUND_KM,
    TERMINAL_ALT_M,
    Recent,
    find_departures,
    landing_course_votes,
    landing_sequence,
    predict_entry,
    returning,
)
from .config import Config
from .data import rare_match
from .geo import FPM_PER_MS, FT_PER_M, KT_PER_MS, angle_diff, bearing_deg, haversine_km
from .issues import Issues
from .model import ARR, DEP, OVF, DisplayModel, Flight, State
from .routes import leg_route
from .view import Sighting, in_view, sighting, visibility

log = logging.getLogger("build")

AROUND_MAX = 60         # so viele Flugzeuge bekommt der Kompass der Webseite höchstens (DisplayModel.around)

# Wann eine Route von hexdb zur Bewegung passt (_Builder._moves_along)
NEAR_ORIGIN_KM = 100    # so nah am Anfang der Route muss das Flugzeug steigen
NEAR_DEST_KM = 25       # so nah am Ziel zählt nur das Sinken, nicht der Kurs
TOWARDS_DEG = 45        # sonst darf der Kurs so weit vom Ziel abweichen
CLIMB_M_PER_KM = 200    # steiler steigt und ...
DESCENT_M_PER_KM = 80   # ... steiler sinkt niemand; mit etwas Luft, siehe dort
SHORTLIST = 8          # so viele Kandidaten werden per Route als Airline oder nicht eingeordnet
EMERGENCY = {"7700": "NOTFALL", "7600": "FUNKAUSFALL", "7500": "ENTFÜHRUNG"}

Candidate = tuple[State, Sighting, int]          # Flugzeug, Sichtung, Sichtbarkeit (view.visibility)


def _towards_airport(cfg: Config, s: State) -> bool:
    return (s.track_deg is not None
            and angle_diff(s.track_deg, bearing_deg(s.lat, s.lon, cfg.airport_lat, cfg.airport_lon)) < 90)


async def build_model(cfg: Config, states: list[State], adsb, names: dict[str, dict],
                      horizon_s: float = 0, prev_course: float | None = None, issues: Issues | None = None,
                      route_files=None, origins=None, source: str = "live", recent: Recent | None = None,
                      rare: dict | None = None, noted: set[str] | None = None, hexdb=None) -> DisplayModel:
    """adsb: adsbdb.AdsbDb (Routen, Flugzeugtypen). names: data/airlines.json.
    horizon_s: Zeit bis zum nächsten Abruf, für die Sichtfeld-Vorschau.
    prev_course: Landerichtung vom letzten Abruf, falls gerade niemand landet.
    issues: sammelt Auffälligkeiten. route_files, origins: weitere Routenquellen, optional.
    recent: wer zuletzt hier landete oder startete, über Abrufe hinweg (airport.Recent). Nachgeführt wird es
    danach, einmal je Abruf (airfield.Airfield.observe): Bauen mehrere Panels im selben Abruf, sehen alle denselben
    Stand.
    rare: seltene Typen und Betreiber (data.load_rare), für Flight.rare.
    noted: was in diesem Abruf schon nach /issues gemeldet ist. Panels, die im selben Abruf ihr Modell bauen, teilen es
    (main.App._poll): So zählt jede Auffälligkeit einmal je Abruf, nicht je Panel."""
    b = _Builder(cfg, adsb, names, issues, origins, recent, rare, noted, hexdb)
    if route_files is not None:
        # nur, wer eine Route brauchen kann, nicht der ganze Statistik-Abruf (SCAN_RADIUS_KM)
        b.stops = await route_files.routes([
            s for s in states if callsign_airline(s.callsign) and needs_route(cfg, s)])
    cands = candidates(cfg, states, horizon_s)
    if cfg.has_airport:
        # Die Landefolge vor der Auswahl: Wer hier landet, geht Überflügen vor (rank)
        course, votes = landing_course_votes(cfg, states, cfg.runway_course if prev_course is None else prev_course)
        b.seq, b.etas = await landing_sequence(cfg, states, names, course, b.route_for)
    else:                               # ohne Flughafen (AIRPORT=-): keine Landerichtung, keine Landefolge
        course, votes = None, 0
        b.seq, b.etas = {}, {}
    ranked = await b.rank(cands)
    flights =[await b.flight(s, v, vis, route, airline) for s, v, vis, route, airline in ranked[:cfg.max_flights]]
    flights.sort(key=lambda f: (f.seq is None, f.seq or 0))    # Landende in Landefolge, #1 zuerst

    # Für den Leerlauf: wann kommt wer ins Sichtfeld, auch über den nächsten Abruf hinaus,
    # wer startet gerade, wer landet als nächstes
    preds = {s.icao24: predict_entry(cfg, s, course, s.icao24 in b.seq) for s, _, _ in cands}
    routes = {s.callsign: await b.route_for(s) for s in states
              if callsign_airline(s.callsign) and (s.icao24 in b.seq or (needs_route(cfg, s)
                                                   and haversine_km(cfg.airport_lat, cfg.airport_lon, s.lat, s.lon)
                                                   <= DEP_AIR_KM))}
    for s in states:
        if s.icao24 in b.seq and s.callsign in routes:
            b.note(s, routes[s.callsign])
    in_view_ids = {s.icao24 for s, _, vis in cands if vis > 0}
    model = DisplayModel(flights=flights, source=source, empty=not flights,
                         nearby=_nearby(cfg, cands, b.seq, b.etas, preds), around=_around(cfg, states, names),
                         departures=find_departures(cfg, states, routes, names) if cfg.has_airport else [],
                         arrivals=_arrivals(states, b.seq, b.etas, routes, in_view_ids, names),
                         landing_course=course, course_votes=votes, alert=find_alert(cfg, states, names))
    await b.upcoming(model, cands, preds, {f.icao24 for f in flights})
    return model


def needs_route(cfg: Config, s: State) -> bool:
    """Wer eine Route brauchen kann: in der Luft im Anzeigeradius oder in der
    Landefolge, am Boden nur, wer am Platz rollt (Karte "departures")."""
    d_ap = haversine_km(cfg.airport_lat, cfg.airport_lon, s.lat, s.lon)
    if s.on_ground:
        return d_ap <= DEP_GROUND_KM and (s.velocity_ms or 0.0) * KT_PER_MS >= 5
    return haversine_km(cfg.home_lat, cfg.home_lon, s.lat, s.lon) <= cfg.radius_km or d_ap <= APPROACH_AREA_KM


def candidates(cfg: Config, states: list[State], horizon_s: float) -> list[Candidate]:
    """In der Luft, im Radius, unter MAX_ALT_M; Sichtbares zuerst, dann die kürzeste Sichtlinie."""
    out = []
    for s in states:
        if s.on_ground:
            continue
        if s.baro_alt_m is not None and s.baro_alt_m > cfg.max_alt_m:
            continue
        v = sighting(cfg, s.lat, s.lon, s.alt_m)
        if v.dist_km > cfg.radius_km:
            continue
        out.append((s, v, visibility(cfg, s, horizon_s)))
    out.sort(key=lambda c: (c[2] == 0, c[1].slant_km))
    return out


def classify(s: State, origin: str, dest: str, local: str, guess: bool = True) -> str:
    """Ankunft, Abflug oder Überflug. Ohne Route raten aus Höhe und Steigrate,
    aber nur bei Airlines (guess): Ein landender Rettungshubschrauber fliegt
    zur Klinik, nicht zum Flughafen. Ohne Flughafen (local leer, guess False)
    ist alles ein Überflug."""
    if dest and dest == local:
        return ARR
    if origin and origin == local:
        return DEP
    if not guess:
        return OVF
    alt = s.baro_alt_m or 99999
    vr = s.vrate_ms or 0.0
    if alt < TERMINAL_ALT_M and vr < -2:
        return ARR
    if alt < TERMINAL_ALT_M and vr > 2:
        return DEP
    return OVF


def find_alert(cfg: Config, states: list[State], names: dict[str, dict]) -> dict | None:
    """Das nächste Flugzeug in der Luft mit Notfall-Squawk (7700, 7600, 7500)."""
    hits = []
    for s in states:
        if s.on_ground or s.squawk not in EMERGENCY:
            continue
        v = sighting(cfg, s.lat, s.lon, s.alt_m)
        if v.dist_km > cfg.fetch_radius_km:
            continue
        code = callsign_airline(s.callsign)
        hits.append((v.dist_km, {
            "callsign": s.callsign or s.icao24.upper(), "icao24": s.icao24, "squawk": s.squawk,
            "meaning": EMERGENCY[s.squawk], "type": s.actype,
            "airline": names[code]["name"] if code in names else "",
            "dist_km": round(v.dist_km, 1), "az": round(v.az), "elev": round(v.elev, 1),
            "alt_ft": int(s.baro_alt_m * FT_PER_M) if s.baro_alt_m is not None else None,
            "in_view": in_view(cfg, v)}))
    return min(hits, key=lambda h: h[0])[1] if hits else None


def _around(cfg: Config, states: list[State], names: dict[str, dict]) -> list[dict]:
    """Die nächsten AROUND_MAX in der Luft im Abrufradius, auch was das Panel nicht zeigt: Der Kompass der Webseite
    sagt damit, warum eines fehlt (zu weit, zu hoch, nicht im Fenster, privat). other: keine Airline."""
    out = []
    for s in states:
        if s.on_ground:
            continue
        v = sighting(cfg, s.lat, s.lon, s.alt_m)
        if v.dist_km <= cfg.fetch_radius_km:
            out.append({"callsign": s.callsign or s.icao24.upper(), "icao24": s.icao24, "az": round(v.az) % 360,
                        "elev": round(v.elev, 1), "dist_km": round(v.dist_km, 1),
                        "alt_m": round(s.baro_alt_m) if s.baro_alt_m is not None else None,
                        "other": not is_airline(s.callsign, {}, names, s.category, s.military)})
    return sorted(out, key=lambda p: p["dist_km"])[:AROUND_MAX]


def _nearby(cfg: Config, cands: list[Candidate], seq: dict[str, int], etas: dict[str, float],
            preds: dict[str, tuple | None]) -> list[dict]:
    """Alle Flugzeuge im Radius, für Radar, "Nächster" und zum Eichen des Sichtfelds."""
    return [{"callsign": s.callsign or s.icao24.upper(), "icao24": s.icao24, "type": s.actype, "az": round(v.az),
             "elev": round(v.elev, 1), "dist_km": round(v.dist_km, 1),
             "alt_ft": int(s.baro_alt_m * FT_PER_M) if s.baro_alt_m is not None else None,
             "in_view": ("no", "soon", "now")[vis], "seq": seq.get(s.icao24),
             "land_eta_s": round(etas[s.icao24]) if s.icao24 in etas else None,
             "eta_s": round(preds[s.icao24][0]) if preds[s.icao24] else None,
             "status": ARR if s.icao24 in seq else classify(s, "", "", cfg.local_airport_iata,
                                                            guess=cfg.has_airport)}
            for s, v, vis in cands]


def _arrivals(states: list[State], seq: dict[str, int], etas: dict[str, float], routes: dict[str, dict],
              in_view_ids: set[str], names: dict[str, dict]) -> list[dict]:
    """Die Landefolge mit Herkunft und Sekunden bis zum Aufsetzen (Karte "arrivals")."""
    by_icao = {s.icao24: s for s in states}
    out = []
    for icao, pos in sorted(seq.items(), key=lambda kv: kv[1]):
        s = by_icao[icao]
        route = routes.get(s.callsign, {})
        if not route_plausible(route, s.lat, s.lon):
            route = {}
        elif route.get("unsure"):                       # ohne Flugspur lieber keine Herkunft
            route = {**route, "origin": ""}
        code = callsign_airline(s.callsign)
        out.append({"callsign": s.callsign, "icao24": icao, "seq": pos, "eta_s": round(etas[icao]),
                    "airline": short_airline(route.get("airline", ""), route.get("airline_icao") or code, names)
                               or s.callsign,
                    "origin": route.get("origin", ""), "type": s.actype, "in_view": icao in in_view_ids})
    return out


class _Builder:
    """Was alle Schritte eines Abrufs brauchen: Quellen, Stationen der Flüge, Landefolge."""

    def __init__(self, cfg: Config, adsb, names: dict[str, dict], issues: Issues | None, origins,
                 recent: Recent | None = None, rare: dict | None = None, noted: set[str] | None = None,
                 hexdb=None):
        self.cfg = cfg
        self.adsb = adsb
        self.names = names
        self.issues = issues
        self.origins = origins
        self.recent = recent
        self.rare = rare or {"types": {}, "callsigns": {}}
        self.hexdb = hexdb
        self.back: dict[str, dict] = {}      # Callsign -> Route des Hinflugs, wenn es gerade zurückfliegt
        self.stops: dict[str, list] = {}     # Stationen aus den Streckenlisten, pro Callsign
        self.seq: dict[str, int] = {}        # icao24 -> Platz in der Landefolge
        self.etas: dict[str, float] = {}     # icao24 -> Sekunden bis zum Aufsetzen
        self._noted: set[str] = set() if noted is None else noted   # in diesem Abruf schon nach /issues gemeldet

    async def route_for(self, s: State) -> dict:
        """Route von adsbdb, Teilstrecke aus den Streckenlisten, wenn sie zur Position passt, sonst aus hexdb. Eine
        Strecke ab hier für ein Flugzeug, das hier landet, ist der Hinflug: weg damit
        (Herkunft dann aus der Flugspur). Kennt adsbdb das Callsign nicht, kommt der
        Betreibername zum Code dazu (AWH91J -> Aerowest), nur als Name: Airline oder
        nicht entscheidet weiter is_airline."""
        route = await self.adsb.route(s.callsign)
        code = callsign_airline(s.callsign)
        if code and code not in self.names and not route.get("airline"):
            operator = await self.adsb.airline(code)
            if operator:
                route = {**route, "airline": operator}
        hint = self.recent.hint(s) if self.recent is not None else None
        leg = leg_route(self.stops.get(s.callsign) or [], s, self.cfg.local_airport_iata, hint)
        if leg and route_plausible(leg, s.lat, s.lon) and (self._fits(leg, s) or not self._fits(route, s)):
            route = {**route, **leg}
        if self.hexdb is not None and code and s.squawk not in EMERGENCY and not self._fits(route, s):
            leg = leg_route(await self.hexdb.stops(s.callsign), s, self.cfg.local_airport_iata, hint)
            if leg and route_plausible(leg, s.lat, s.lon) and self._moves_along(leg, s, hint):
                route = {**route, **leg, "unsure": True}
        away = route_plausible(route, s.lat, s.lon) and flying_away(route, s)
        if away:
            self.back[s.callsign] = route
        if away or returning(self.cfg, s, route, hint):
            route = {k: v for k, v in route.items() if k not in ("origin", "dest", "origin_pos", "dest_pos")}
        return route

    def _moves_along(self, route: dict, s: State, hint: str | None) -> bool:
        """Bewegt sich das Flugzeug so, wie die Route es sagt? hexdb kennt oft nur eine Richtung oder eine alte Strecke,
        darum zählt sie im Zweifel nicht: Landet oder startet es hier (hint), muss sie hier enden oder beginnen. Die
        Höhe muss zu Anfang und Ziel passen. Nah am Anfang muss es steigen, dicht am Ziel sinken, und außer im Anflug
        ungefähr aufs Ziel zufliegen; am Boden und bis es eingedreht hat, bleibt das Ziel offen."""
        home, vrate = self.cfg.local_airport_iata, s.vrate_ms or 0
        if (hint == "arr" and route["dest"] != home) or (hint == "dep" and route["origin"] != home):
            return False
        if s.on_ground:
            return hint == "arr"
        if s.alt_m is None or s.track_deg is None:
            return False
        if (home not in (route["origin"], route["dest"]) and s.alt_m < TERMINAL_ALT_M
                and haversine_km(self.cfg.airport_lat, self.cfg.airport_lon, s.lat, s.lon) < APPROACH_AREA_KM):
            return False
        from_origin, to_dest = (haversine_km(s.lat, s.lon, *route[k]) for k in ("origin_pos", "dest_pos"))
        if s.alt_m > 1000 + CLIMB_M_PER_KM * from_origin or s.alt_m > 3000 + DESCENT_M_PER_KM * to_dest:
            return False                                # überfliegt den Flughafen
        off = angle_diff(s.track_deg, bearing_deg(s.lat, s.lon, *route["dest_pos"]))
        if hint == "arr":                               # waagerecht vom Platz weg: vielleicht doch ein Start
            return vrate <= -1.0 or (vrate < 1.0 and off < 90)
        if to_dest < NEAR_DEST_KM:
            return vrate <= -1.0
        if from_origin < min(NEAR_ORIGIN_KM, to_dest) and vrate < (-1.0 if hint == "dep" else 1.0):
            return False
        return off <= TOWARDS_DEG

    @staticmethod
    def _fits(route: dict, s: State) -> bool:
        return bool(route.get("origin") and route.get("dest") and route_plausible(route, s.lat, s.lon)
                    and not flying_away(route, s))

    async def rank(self, cands: list[Candidate]) -> list[tuple[State, Sighting, int, dict, bool]]:
        """(State, Sichtung, Sichtbarkeit, Route, Airline) in Anzeigereihenfolge. Ob
        Airline oder nicht, braucht die Route, deshalb nur für die vordersten."""
        pool = [c for c in cands if c[2] > 0] if self.cfg.view_only else cands
        ranked = []
        for s, v, vis in pool[:SHORTLIST]:
            route = await self.route_for(s)
            airline = self.note(s, route)
            if airline or self.cfg.show_other:
                ranked.append((s, v, vis, route, airline))
        # Reicht MAX_FLIGHTS nicht für alle: sichtbar vor unsichtbar; Airlines, die hier landen
        # oder starten; Privatflieger, die das tun; Airline-Überflüge; Privat-Überflüge; darin
        # jetzt vor gleich und die kürzere Sichtlinie
        ranked.sort(key=lambda r: (r[2] == 0, not self.here(r[0], r[3], r[4]), not r[4], -r[2], r[1].slant_km))
        return [r for r in ranked if r[2] > 0] or ranked

    def here(self, s: State, route: dict, airline: bool) -> bool:
        """Landet oder startet am Heimatflughafen: in der Landefolge, laut Route oder,
        bei Airlines ohne Route, nach Höhe und Steigrate, wie der Status im Flug."""
        if s.icao24 in self.seq:
            return True
        ok = route_plausible(route, s.lat, s.lon)
        origin, dest = (route.get("origin", ""), route.get("dest", "")) if ok else ("", "")
        return classify(s, origin, dest, self.cfg.local_airport_iata, guess=airline and self.cfg.has_airport) != OVF

    def _once(self, key: str) -> bool:
        """Zum ersten Mal in diesem Abruf (für alle Panels, die ihn teilen)? Dann gilt es ab jetzt als gemeldet."""
        if key in self._noted:
            return False
        self._noted.add(key)
        return True

    def note(self, s: State, route: dict) -> bool:
        """Airline oder nicht; unbekannte oder anders benannte Betreiber einmal pro
        Abruf nach /issues (Kandidaten für airlines.json)."""
        airline = is_airline(s.callsign, route, self.names, s.category, s.military)
        if self.issues is not None and self._once(s.icao24):
            note_operator(self.issues, s, route, self.names, airline)
        return airline

    async def upcoming(self, model: DisplayModel, cands: list[Candidate], preds: dict, shown: set[str]) -> None:
        """Der nächste, der ins Sichtfeld kommt (Karte "next"): große Flugzeuge mit
        Airline-Callsign zuerst."""
        coming = [(s, v, preds[s.icao24]) for s, v, vis in cands
                  if vis == 0 and s.icao24 not in shown and preds[s.icao24] and preds[s.icao24][0] > 0]
        if not coming:
            return

        def rank(c):
            s, _, p = c
            big = bool(callsign_airline(s.callsign)) or s.category in AIRLINER_CATEGORIES
            return (not big, p[0])

        s, v, p = min(coming, key=rank)
        route = await self.route_for(s)
        airline = is_airline(s.callsign, route, self.names, s.category, s.military)
        if airline or self.cfg.show_other:
            model.upcoming = await self.flight(s, v, 0, route, airline, note=False)
            model.upcoming_eta_s, model.upcoming_az, model.upcoming_via = round(p[0]), round(p[1]), p[2]

    async def flight(self, s: State, v: Sighting, vis: int, route: dict, airline: bool,
                     note: bool = True) -> Flight:
        """Ein Flug fürs Panel. note: Auffälligkeiten (unpassende oder fehlende Route) melden."""
        cfg, names = self.cfg, self.names
        issues = self.issues if note else None
        ac = await self.adsb.aircraft(s.icao24)
        origin, dest = route.get("origin", ""), route.get("dest", "")
        if not route_plausible(route, s.lat, s.lon):
            log.info("Route %s %s-%s passt nicht zur Position, verworfen", s.callsign, origin, dest)
            if issues is not None and self._once(f"route_implausible:{s.callsign}"):
                issues.note("route_implausible", s.callsign, s.callsign, route=f"{origin}-{dest}",
                            pos=[round(s.lat, 2), round(s.lon, 2)])
            origin = dest = ""
        # Herkunft aus der Flugspur, wenn keine Datenbank sie kennt (EJU9047: Spur beginnt
        # in Orly) oder nur hexdb: Widerspricht die Spur, ist dessen Strecke veraltet. Nur für Flüge mit
        # Betreiber-Callsign; Landende enden hier.
        if (not origin or route.get("unsure")) and self.origins is not None and callsign_airline(s.callsign):
            o = await self.origins.origin(s.icao24, s.callsign)
            if o and route.get("unsure") and o["origin"] != origin:
                origin = dest = ""
            # Beginnt die Spur am eigenen Platz, wäre "BER→BER" nichts wert: Wer sinkt oder auf den Platz zufliegt,
            # kommt von einem Rundflug zurück (Herkunft offen), sonst startete er eben und fliegt flach (Ziel offen).
            home = bool(o) and o["origin"] == cfg.local_airport_iata
            if o and not (home and s.icao24 in self.seq and (returning(cfg, s, o) or _towards_airport(cfg, s))):
                origin = o["origin"]
                back = self.back.get(s.callsign, {})
                if not dest and not home and s.icao24 in self.seq:
                    dest = cfg.local_airport_iata
                elif not dest and back.get("dest") == origin:       # laut Spur am Ziel des Hinflugs gestartet: zurück
                    dest = back["origin"]
                elif not dest and back.get("origin") == origin:     # doch der Hinflug, es kehrt unterwegs um
                    dest = back["dest"]
        if airline and not (origin or dest) and issues is not None and self._once(f"route_unknown:{s.callsign}"):
            issues.note("route_unknown", callsign_airline(s.callsign) or s.callsign, s.callsign)
        # Betreiber auch ohne Ziffer im Callsign (BPOBER -> Bundespolizei), nur für den Namen
        airline_icao = (route.get("airline_icao") or callsign_airline(s.callsign)
                        or (s.callsign[:3] if s.callsign[:3] in names else ""))
        # Logo-Code: airlines.json zuerst (Marke statt Tochter-AOC, z. B. Malta Air -> FR;
        # leer = Logo per ICAO, wenn der IATA-Code doppelt vergeben ist), sonst adsbdb.
        if not airline:
            airline_iata = ""
        elif airline_icao in names:
            airline_iata = names[airline_icao]["iata"]
        else:
            airline_iata = route.get("airline_iata", "")
        # Name und Bezeichnung: Airlines aus airlines.json oder adsbdb; sonst Betreiber
        # (Christoph 31, Bundespolizei) oder Kennzeichen, dazu was es ist. Nie der Halter
        # aus adsbdb: bei Privatflugzeugen eine Privatperson.
        if airline:
            name, label = short_airline(route.get("airline", "") or ac.get("operator", ""), airline_icao, names), ""
        else:
            name, label = describe(s.callsign, s.category, s.registration, names, s.military)
            if name == s.callsign and route.get("airline"):
                name = short_airline(route["airline"], airline_icao, names)   # Betreiber statt Rufzeichen
        f = Flight(
            icao24=s.icao24,
            callsign=s.callsign or s.icao24.upper(),
            status=classify(s, origin, dest, cfg.local_airport_iata, guess=airline and cfg.has_airport),
            dist_km=round(v.dist_km, 1),
            bearing=round(v.az),
            alt_ft=int(s.baro_alt_m * FT_PER_M) if s.baro_alt_m is not None else None,
            speed_kt=int(s.velocity_ms * KT_PER_MS) if s.velocity_ms is not None else None,
            track=int(s.track_deg) if s.track_deg is not None else None,
            vrate_fpm=int(s.vrate_ms * FPM_PER_MS) if s.vrate_ms is not None else None,
            origin=origin, dest=dest,
            airline=name,
            airline_icao=airline_icao,
            airline_iata=airline_iata,
            actype=s.actype or ac.get("type", ""),
            kind="airline" if airline else "other",
            visible=vis > 0,
            elev_deg=round(v.elev, 1),
            seq=self.seq.get(s.icao24),
            label=label,
            rotorcraft=aircraft_class(s.category, s.registration or registration(s.callsign)) == "Hubschrauber",
            land_eta_s=round(self.etas[s.icao24]) if s.icao24 in self.etas else None,
            rare=bool(rare_match(self.rare, s.callsign, s.actype or ac.get("type", ""),
                                 unknown_military(s.callsign, s.military, names))[0]),
        )
        if f.seq is not None and f.status != ARR:
            f.status = ARR          # in der Landefolge, auch wenn die Route nichts sagt
        return f

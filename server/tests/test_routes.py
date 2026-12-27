"""Routen: Streckenlisten, Teilstrecke bei mehreren Stationen, Richtung über Abrufe hinweg,
Plausibilität."""

import asyncio

from conftest import BER, DATA, NAMES, FakeAdsb, make_cfg, state
from flightpanel.airlines import flying_away, route_plausible
from flightpanel.airport import Recent, returning
from flightpanel.build import build_model
from flightpanel.cache import Cache
from flightpanel.data import load_airports
from flightpanel.db import Db
from flightpanel.geo import destination
from flightpanel.hexdb import HexDb
from flightpanel.routes import RouteFiles, Stop, leg_route, normalize, stops_of

NCE = (43.6584, 7.2159)
PMI = (39.5517, 2.7388)
HAM = (53.6304, 9.9882)


def stops(*named):
    return [Stop(iata, *pos) for iata, pos in named]


ROUND_TRIP = stops(("BER", BER), ("NCE", NCE), ("BER", BER))      # EWG9SK


def leg(s, hint=None):
    r = leg_route(ROUND_TRIP, s, "BER", hint)
    return (r["origin"], r["dest"]) if r else None


HEAD = "\ufeffCallsign,Code,Number,AirlineCode,AirportCodes\r\n"
LISTS = {"EWG-all": HEAD + "EWG9SK,EWG,9SK,EWG,EDDB-LFMN-EDDB\r\nEWG9S,EWG,9S,EWG,EDDH-LEPA\r\n"
                           "EWG7,EWG,7,EWG,EDDT-LEPA\r\n",
         "EZY-1": HEAD + "EZY12AB,EZY,12AB,EZY,EGKK-EDDB\r\n"}


class Response:
    def __init__(self, status, text=""):
        self.status, self.body, self.headers = status, text.encode(), {"ETag": '"1"'}
        self.content_length = len(self.body)

    async def read(self):
        return self.body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class Lists:
    """Der Server mit den Listen: 404 für fehlende, 304 bei passendem ETag, 500 wenn down."""
    def __init__(self):
        self.asked, self.down = [], False

    def get(self, url, headers, timeout):
        name = url.rsplit("/", 1)[1].removesuffix(".csv")
        assert f"/{name[0]}/" in url
        self.asked.append(name)
        if self.down:
            return Response(500)
        if name not in LISTS:
            return Response(404)
        return Response(304) if headers.get("If-None-Match") else Response(200, LISTS[name])


def ask(files, *callsigns):
    found = asyncio.run(files.routes([state(icao=cs, cs=cs) for cs in callsigns]))
    return {cs: [s.iata for s in st] for cs, st in found.items()}


def make_files(tmp_path):
    return RouteFiles(Lists(), Cache(Db(str(tmp_path / "c.db"))), load_airports(DATA))


def test_route_lists_whole_split_and_missing(tmp_path):
    files = make_files(tmp_path)
    assert ask(files, "EWG9SK", "EWG9S", "EZY012AB", "XYZ1", "EWG8", "DEABC", "") == {
        "EWG9SK": ["BER", "NCE", "BER"], "EWG9S": ["HAM", "PMI"],
        "EZY012AB": ["LGW", "BER"],     # große Airline: Datei je erster Ziffer, führende Null fällt weg
        "XYZ1": [], "EWG8": []}         # Betreiber oder Flug unbekannt; Kennzeichen werden nie gefragt
    assert sorted(files.session.asked) == ["EWG-all", "EZY-1", "EZY-all", "XYZ-1", "XYZ-all"]
    ask(files, "EWG9SK", "EZY012AB", "EWG5")                        # alles schon da
    assert len(files.session.asked) == 5 and files.last_error is None


def test_route_with_closed_airport_is_dropped(tmp_path):
    assert ask(make_files(tmp_path), "EWG7") == {"EWG7": []}        # Tegel
    assert stops_of("EDDB", {}) == [] and stops_of("", {}) == []


def test_route_lists_survive_an_outage(tmp_path):
    files = make_files(tmp_path)
    files.session.down = True
    assert ask(files, "EWG9SK") == {} and files.last_error == "HTTP 500"
    ask(files, "EWG9SK")
    assert files.session.asked == ["EWG-all"]                       # nicht bei jedem Abruf wieder
    ask(files, "EZY12AB")
    assert files.session.asked == ["EWG-all"]                       # und nach einem 500 kurz gar keine Datei
    files.session.down = False
    files._files["EWG-all"].until = files._pause_until = 0
    assert ask(files, "EWG9SK") == {"EWG9SK": ["BER", "NCE", "BER"]} and files.last_error is None
    files._files["EWG-all"].until = 0
    assert ask(files, "EWG9S") == {"EWG9S": ["HAM", "PMI"]}         # 304: die Liste von gestern gilt weiter
    files._files["EWG-all"].until = 0
    files.session.down = True
    assert ask(files, "EWG8") == {"EWG8": []} and files.last_error == "HTTP 500"


def test_route_lists_that_vanish(tmp_path, monkeypatch):
    """404 für eine Datei, die es gab: der alte Stand gilt weiter, der Fehler steht in /health. Erst nach Tagen gilt
    sie als weg. Fehlen alle, ist die Adresse veraltet; dann merkt sich der Zwischenspeicher nichts."""
    files = make_files(tmp_path)
    ask(files, "EWG9SK")
    monkeypatch.delitem(LISTS, "EWG-all")
    f = files._files["EWG-all"]
    f.until = 0
    assert ask(files, "EWG9S") == {"EWG9S": ["HAM", "PMI"]} and "fehlt" in files.last_error
    f.until, f.gone = 0, f.gone - 4 * 24 * 3600
    assert ask(files, "EWG8") == {"EWG8": []} and files.last_error is None
    (tmp_path / "x").mkdir()
    files = make_files(tmp_path / "x")
    assert ask(files, *(f"X{c}Y1" for c in "ABCDEFGH")) == {} and "Adresse veraltet" in files.last_error
    assert len(files.session.asked) == 16


def test_normalize_like_the_lists():
    assert normalize("EZY0001") == ("EZY", "1") and normalize("EZY00AB") == ("EZY", "0AB")
    assert normalize("EZY0000") == ("EZY", "0") and normalize("EWG9SK") == ("EWG", "9SK")
    assert normalize("DEABC") is None and normalize("") is None


def test_a_sightseeing_flight_does_not_come_from_its_destination():
    """Start und Landung in BER mit demselben Callsign: "?→BER" statt "BER→BER"."""
    class Origins:
        async def origin(self, icao24, callsign):
            return {"origin": "BER", "origin_pos": list(BER)}

    lat, lon = destination(BER[0], BER[1], 69, 15)
    landing = state(cs="EZY1", lat=lat, lon=lon, alt=800, track=249, vrate=-4)
    f = asyncio.run(build_model(make_cfg(), [landing], FakeAdsb(), NAMES, origins=Origins())).flights[0]
    assert f.seq == 1 and (f.origin, f.dest) == ("", "")
    level = state(cs="EZY1", lat=lat, lon=lon, alt=900, track=249, vrate=0)
    f = asyncio.run(build_model(make_cfg(), [level], FakeAdsb(), NAMES, origins=Origins())).flights[0]
    assert (f.origin, f.dest) == ("", "")                       # auch flach vor dem Gleitpfad
    level = state(cs="EZY1", lat=lat, lon=lon, alt=1500, track=69, vrate=0)
    f = asyncio.run(build_model(make_cfg(), [level], FakeAdsb(), NAMES, origins=Origins())).flights[0]
    assert (f.origin, f.dest) == ("BER", "")                    # gerade gestartet, fliegt flach
    away = state(cs="EZY1", lat=lat, lon=lon, alt=1800, track=69, vrate=8)
    f = asyncio.run(build_model(make_cfg(), [away], FakeAdsb(), NAMES, origins=Origins())).flights[0]
    assert f.origin == "BER"


LYS = (45.7256, 5.0811)


class Hex:
    def __init__(self, *found):
        self.found, self.asked = list(found), []

    async def stops(self, callsign):
        self.asked.append(callsign)
        return self.found


def _over(track, alt=9000):
    """Auf halber Strecke zwischen BER und NCE."""
    return state(cs="EWG77", lat=(BER[0] + NCE[0]) / 2, lon=(BER[1] + NCE[1]) / 2, alt=alt, track=track)


def _wide():
    return make_cfg(home_lat=48.0, home_lon=10.4, max_alt_m=13000, radius_km=150)


def _flight(s, adsb, **kw):
    f = asyncio.run(build_model(_wide(), [s], adsb, NAMES, **kw)).flights[0]
    return f.origin, f.dest


ONLY_OUTBOUND = {"EWG77": {"origin": "BER", "dest": "NCE", "origin_pos": list(BER), "dest_pos": list(NCE)}}


def test_a_route_against_the_heading_is_the_outbound_flight():
    """Die Datenbank kennt nur BER-NCE, das Flugzeug fliegt nach Norden: Rückflug, wenn die Spur in Nizza beginnt."""
    class Origins:
        def __init__(self, iata, pos):
            self.found = {"origin": iata, "origin_pos": list(pos)}

        async def origin(self, icao24, callsign):
            return self.found

    adsb = FakeAdsb(ONLY_OUTBOUND)
    assert _flight(_over(195), adsb) == ("BER", "NCE")
    assert _flight(_over(15), adsb) == ("", "")
    assert _flight(_over(15), adsb, origins=Origins("NCE", NCE)) == ("NCE", "BER")
    assert _flight(_over(15, alt=3000), adsb) == ("BER", "NCE")         # tief: Der Kurs sagt nichts
    # Start nicht am Ziel des Hinflugs: Ziel offen
    assert _flight(_over(15), adsb, origins=Origins("LYS", LYS)) == ("LYS", "")


def test_hexdb_is_asked_only_without_a_fitting_route():
    fits, wrong = Hex(Stop("NCE", *NCE), Stop("BER", *BER)), Hex(Stop("LIS", 38.77, -9.13), Stop("OPO", 41.24, -8.68))
    assert _flight(_over(195), FakeAdsb(ONLY_OUTBOUND), hexdb=fits) == ("BER", "NCE") and not fits.asked
    assert _flight(_over(15), FakeAdsb(ONLY_OUTBOUND), hexdb=fits) == ("NCE", "BER")
    assert _flight(_over(15), FakeAdsb(), hexdb=fits) == ("NCE", "BER")
    assert _flight(_over(15), FakeAdsb(), hexdb=wrong) == ("", "")


def test_the_right_direction_wins_whichever_source_has_it():
    class Lists:
        async def routes(self, states):
            return {"EWG77": stops(("BER", BER), ("NCE", NCE))}

    back = {"EWG77": {"origin": "NCE", "dest": "BER", "origin_pos": list(NCE), "dest_pos": list(BER)}}
    assert _flight(_over(15), FakeAdsb(back), route_files=Lists()) == ("NCE", "BER")


def test_a_detour_is_not_the_way_back():
    """Helsinki-Tokio um Russland herum: erst nach Süden, weg von beiden."""
    route = {"origin_pos": [60.32, 24.96], "dest_pos": [35.76, 140.39]}
    assert not flying_away(route, state(lat=56, lon=24, alt=10000, track=180))


def test_hexdb_does_not_turn_an_arrival_into_a_departure():
    lat, lon = destination(BER[0], BER[1], 69, 25)
    only_out = Hex(Stop("BER", *BER), Stop("NCE", *NCE))
    for vrate, dest in ((0, ""), (8, "NCE")):
        s = state(cs="EWG77", lat=lat, lon=lon, alt=2000, track=249, vrate=vrate)
        f = asyncio.run(build_model(make_cfg(), [s], FakeAdsb(), NAMES, hexdb=only_out)).flights[0]
        assert f.dest == dest
    only_in = Hex(Stop("NCE", *NCE), Stop("BER", *BER))
    lat, lon = destination(BER[0], BER[1], 249, 12)
    s = state(cs="EWG77", lat=lat, lon=lon, alt=1500, track=249, vrate=10)
    m = asyncio.run(build_model(make_cfg(), [s], FakeAdsb(), NAMES, hexdb=only_in))
    assert m.flights[0].status == "DEP" and not m.arrivals and m.departures


MUC = (48.3538, 11.7861)
WAW, DUS = (52.1657, 20.9671), (51.2895, 6.7668)


def test_the_track_beats_an_old_route_from_hexdb():
    class Origins:
        async def origin(self, icao24, callsign):
            return {"origin": "ORY", "origin_pos": [48.7253, 2.3594]}

    lat, lon = destination(BER[0], BER[1], 69, 15)
    s = state(cs="EJU9047", lat=lat, lon=lon, alt=800, track=249, vrate=-4)
    old = Hex(Stop("BSL", 47.59, 7.53), Stop("BER", *BER))
    m = asyncio.run(build_model(make_cfg(), [s], FakeAdsb(), NAMES, hexdb=old, origins=Origins()))
    assert (m.flights[0].origin, m.flights[0].dest) == ("ORY", "BER") and m.arrivals[0]["origin"] == ""
    m = asyncio.run(build_model(make_cfg(), [s], FakeAdsb(), NAMES, hexdb=old))
    assert (m.flights[0].origin, m.flights[0].dest) == ("BSL", "BER")


def test_hexdb_counts_only_with_the_movement():
    """Kennt hexdb nur die andere Richtung oder eine alte Strecke, bleibt die Route offen."""
    from flightpanel.build import _Builder
    b = _Builder(make_cfg(), FakeAdsb(), NAMES, None, None)

    def fits(o, d, s, hint=None):
        return b._moves_along({"origin": o[0], "dest": d[0], "origin_pos": o[1], "dest_pos": d[1]}, s, hint)

    ber, nce, muc = ("BER", BER), ("NCE", NCE), ("MUC", MUC)
    out = [state(lat=p[0], lon=p[1], alt=alt, track=200, vrate=10)
           for p, alt in ((destination(*BER, 200, 30), 3200), (destination(*BER, 200, 65), 5500))]
    assert all(fits(ber, nce, s) and not fits(nce, ber, s) for s in out)
    assert all(fits(ber, nce, s, "dep") and not fits(nce, ber, s, "dep") for s in out)
    to_muc = state(lat=47.9, lon=10.0, alt=6500, track=70, vrate=-6)
    assert fits(nce, muc, to_muc) and not fits(muc, nce, to_muc)
    final = state(lat=destination(*BER, 69, 10)[0], lon=destination(*BER, 69, 10)[1], alt=600, track=249, vrate=-4)
    for hint in (None, "arr"):
        assert fits(nce, ber, final, hint) and not fits(("WAW", WAW), ("DUS", DUS), final, hint)
    assert not fits(nce, ber, out[0], "arr")
    lat, lon = destination(*BER, 10, 40)
    assert not fits(ber, nce, state(lat=lat, lon=lon, alt=3500, track=10, vrate=8), "dep")          # nach Norden
    lat, lon = destination(*MUC, 0, 40)
    assert not fits(nce, muc, state(lat=lat, lon=lon, alt=3700, track=0))                           # weg von MUC
    gva, ham = ("GVA", (46.2381, 6.109)), ("HAM", HAM)
    cross = [state(lat=47.9, lon=10.0, alt=11000, track=t) for t in (85, 270, 355)]
    assert [fits(gva, ham, s) for s in cross] == [False, False, True]
    ground = state(lat=BER[0], lon=BER[1], alt=48, ground=True)
    assert not any(fits(ber, nce, ground, h) for h in (None, "dep", "arr"))      # am Boden sagt nichts, ob sie stimmt
    lat, lon = destination(*BER, 250, 10)
    climb = state(lat=lat, lon=lon, alt=1500, track=290, vrate=10)
    cph = ("CPH", (55.6179, 12.656))
    assert not fits(ber, cph, climb, "dep") and not fits(ber, nce, climb, "dep")   # noch nicht eingedreht
    assert fits(ber, nce, state(lat=lat, lon=lon, alt=1500, track=200, vrate=10), "dep")


def test_hexdb_near_home_needs_the_right_height_and_climb():
    from flightpanel.build import _Builder
    b = _Builder(make_cfg(), FakeAdsb(), NAMES, None, None)

    def fits(o, d, bearing, km, hint=None, **kw):
        lat, lon = destination(*BER, bearing, km)
        return b._moves_along({"origin": o[0], "dest": d[0], "origin_pos": o[1], "dest_pos": d[1]},
                              state(lat=lat, lon=lon, **kw), hint)

    ber, nce, muc, waw = ("BER", BER), ("NCE", NCE), ("MUC", MUC), ("WAW", WAW)
    # Gegenanflug nach Westen: Sinkflug, also kein Start nach Nizza
    assert not any(fits(ber, nce, 330, km, alt=alt, track=240, vrate=-6) for km, alt in ((34, 3600), (28, 3100)))
    # Anflug von Westen, waagerecht: kein Start nach Warschau
    assert not any(fits(ber, waw, 270, km, alt=2700, track=88, vrate=0) for km in (42, 34, 28))
    # Überflug in Reiseflughöhe landet und startet hier nicht
    assert not any(fits(muc, ber, 190, km, alt=11000, track=10, vrate=0) for km in (60, 38, 30))
    assert not fits(ber, waw, 90, 28, alt=11000, track=88, vrate=2)
    # Start, der waagerecht fliegt und darum als Landung gilt
    assert not fits(nce, ber, 249, 12, "arr", alt=1500, track=249, vrate=0)
    # Richtig bleibt richtig: Sinkflug aus der Reise, waagerecht im Anflug, waagerecht nach dem Start
    assert fits(nce, ber, 210, 130, alt=9000, track=30, vrate=-8)
    assert fits(nce, ber, 210, 35, "arr", alt=2000, track=30, vrate=0)
    assert fits(ber, nce, 210, 35, "dep", alt=3000, track=210, vrate=0)


def test_turning_back_keeps_the_route_the_track_confirms():
    class Origins:
        async def origin(self, icao24, callsign):
            return {"origin": "BER", "origin_pos": list(BER)}

    out = {"origin": "BER", "dest": "NCE", "origin_pos": list(BER), "dest_pos": list(NCE)}
    adsb = FakeAdsb({"EWG77": out})
    back = Hex(Stop("NCE", *NCE), Stop("BER", *BER))
    lat, lon = destination(*BER, 210, 420)
    for squawk, origins, route in (("", Origins(), ("BER", "NCE")), ("", None, ("NCE", "BER")),
                                   ("7700", None, ("", ""))):
        s = state(cs="EWG77", lat=lat, lon=lon, alt=5500, track=25, vrate=0, squawk=squawk)
        f = asyncio.run(build_model(make_cfg(radius_km=800), [s], adsb, NAMES, hexdb=back, origins=origins)).flights
        assert (f[0].origin, f[0].dest) == route


def test_track_adds_the_origin_and_keeps_a_known_destination():
    class Origins:
        async def origin(self, icao24, callsign):
            return {"origin": "CPH", "origin_pos": [55.6179, 12.656]}

    s = state(cs="EWG77", lat=52.5, lon=13.4, alt=5500, track=200)
    adsb = FakeAdsb({"EWG77": {"origin": "", "dest": "NCE"}})
    f = asyncio.run(build_model(make_cfg(), [s], adsb, NAMES, origins=Origins())).flights[0]
    assert (f.origin, f.dest) == ("CPH", "NCE")


def test_arrivals_keep_the_operator_name_without_an_origin():
    lat, lon = destination(*BER, 69, 15)
    s = state(cs="SVI8222", lat=lat, lon=lon, alt=800, track=249, vrate=-4)
    adsb = FakeAdsb(airlines={"SVI": "Sundance Express Ltd"})
    m = [asyncio.run(build_model(make_cfg(), [s], adsb, NAMES, hexdb=h)).arrivals[0]
         for h in (None, Hex(Stop("NCE", *NCE), Stop("BER", *BER)))]
    assert m[0]["airline"] == m[1]["airline"] != "SVI8222" and m[1]["origin"] == ""


def test_hexdb_answers_are_checked_and_cached(tmp_path):
    class Answer:
        def __init__(self, status, body):
            self.status, self.body = status, body

        async def json(self, content_type=None):
            return self.body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class Session:
        def __init__(self, *answers):
            self.answers, self.urls = list(answers), []

        def get(self, url, **kw):
            self.urls.append(url)
            return self.answers.pop(0)

    session = Session(Answer(200, {"flight": "EWG77", "route": "EDDB-LFMN"}), Answer(404, {}), Answer(200, ["x"]),
                      Answer(503, {}))
    hexdb = HexDb(session, Cache(Db(str(tmp_path / "f.db"))), load_airports(DATA))
    assert [s.iata for s in asyncio.run(hexdb.stops("EWG77"))] == ["BER", "NCE"]
    assert [s.iata for s in asyncio.run(hexdb.stops("EWG77"))] == ["BER", "NCE"] and len(session.urls) == 1
    assert asyncio.run(hexdb.stops("EWG78")) == [] == asyncio.run(hexdb.stops("EWG79")) and not hexdb.last_error
    assert asyncio.run(hexdb.stops("EWG80")) == [] and hexdb.last_error == "HTTP 503"
    session.answers.append(Answer(403, {}))
    assert asyncio.run(hexdb.stops("EWG81")) == [] == asyncio.run(hexdb.stops("EWG82")) and len(session.urls) == 5
    assert asyncio.run(hexdb.stops("../x")) == [] == asyncio.run(hexdb.stops("DEABC")) and len(session.urls) == 5


def test_round_trip_takes_the_leg_the_plane_is_on():
    lat, lon = destination(BER[0], BER[1], 69, 20)                  # 20 km vor BER
    assert leg(state(lat=lat, lon=lon, alt=1200, track=249, vrate=-4)) == ("NCE", "BER")    # sinkt: landet
    assert leg(state(lat=lat, lon=lon, alt=1500, track=210, vrate=8)) == ("BER", "NCE")     # steigt: gestartet
    # Horizontalflug oder am Boden in Platznähe: nur mit Gedächtnis zu sagen, sonst keine Route
    level = state(lat=lat, lon=lon, alt=900, track=69, vrate=0)
    assert leg(level) is None
    assert leg(level, "arr") == ("NCE", "BER") and leg(level, "dep") == ("BER", "NCE")
    taxiing = state(lat=BER[0], lon=BER[1], alt=0, speed=8, ground=True)
    assert leg(taxiing) is None and leg(taxiing, "dep") == ("BER", "NCE")
    # unterwegs, hoch über Bayern: der Kurs entscheidet
    lat, lon = destination(BER[0], BER[1], 215, 400)
    assert leg(state(lat=lat, lon=lon, alt=11000, track=35, vrate=0)) == ("NCE", "BER")
    assert leg(state(lat=lat, lon=lon, alt=11000, track=215, vrate=0)) == ("BER", "NCE")
    assert leg(state(lat=lat, lon=lon, alt=11000, track=None)) is None


def test_stopover_simple_and_unknown_routes():
    via_ber = stops(("PMI", PMI), ("BER", BER), ("HAM", HAM))
    lat, lon = destination(BER[0], BER[1], 200, 30)                 # landet in BER, fliegt danach weiter
    r = leg_route(via_ber, state(lat=lat, lon=lon, alt=1000, track=20, vrate=-3), "BER")
    assert (r["origin"], r["dest"]) == ("PMI", "BER") and r["dest_pos"] == list(BER)
    simple = stops(("PMI", PMI), ("BER", BER))
    assert leg_route(simple, state(lat=lat, lon=lon, alt=0, ground=True), "BER")["origin"] == "PMI"
    assert leg_route([], state()) == {}


def test_route_from_x_to_x_is_not_plausible():
    assert not route_plausible({"origin": "BER", "dest": "BER", "origin_pos": list(BER), "dest_pos": list(BER)},
                               *BER)
    assert route_plausible({"origin": "PMI", "dest": "BER", "origin_pos": list(PMI), "dest_pos": list(BER)},
                           52.0, 13.0)


OUTBOUND = {"origin": "BER", "dest": "NCE", "origin_pos": list(BER), "dest_pos": list(NCE),
            "airline": "Eurowings", "airline_icao": "EWG", "airline_iata": "EW"}


def test_returning_plane_keeps_its_direction_through_level_flight_and_landing():
    # EWG9SK kommt zurück, adsbdb kennt nur den Hinflug BER-NCE
    cfg, adsb, recent = make_cfg(), FakeAdsb({"EWG9SK": OUTBOUND}), Recent()
    lat, lon = destination(BER[0], BER[1], 69, 15)

    def poll(**kw):
        s = state(icao="3c56ec", cs="EWG9SK", **kw)
        m = asyncio.run(build_model(cfg, [s], adsb, NAMES, recent=recent))
        recent.update(m.arrivals, m.departures, m.generated_at)     # einmal je Abruf, wie airfield.Airfield.observe
        return m

    f = poll(lat=lat, lon=lon, alt=800, track=249, vrate=-4).flights[0]          # sinkt im Endanflug
    assert f.status == "ARR" and f.seq == 1 and (f.origin, f.dest) == ("", "")    # "?→BER" statt "BER→NCE"
    assert f.airline == "Eurowings"
    f = poll(lat=lat, lon=lon, alt=800, track=249, vrate=0).flights[0]           # kurz horizontal
    assert f.status == "ARR" and f.seq == 1
    landed = poll(lat=BER[0], lon=BER[1], alt=0, speed=30, ground=True)          # Ausrollen
    assert landed.departures == []
    # ohne Gedächtnis: wer steigt, fliegt ab, auch mit derselben Route
    assert not returning(cfg, state(cs="EWG9SK", lat=lat, lon=lon, alt=800, vrate=8), OUTBOUND)
    assert returning(cfg, state(cs="EWG9SK", lat=lat, lon=lon, alt=800, vrate=0), OUTBOUND, hint="arr")


def test_build_model_leaves_recent_to_the_caller():
    """Bauen mehrere Panels im selben Abruf ihr Modell, sehen alle denselben Stand; nachgeführt wird danach einmal
    (airfield.Airfield.observe). Sonst sähe das zweite Panel schon, was das erste eingetragen hat."""
    recent = Recent()
    lat, lon = destination(BER[0], BER[1], 69, 15)
    s = state(icao="3c56ec", cs="EWG9SK", lat=lat, lon=lon, alt=800, track=249, vrate=-4)
    m = asyncio.run(build_model(make_cfg(), [s], FakeAdsb({"EWG9SK": OUTBOUND}), NAMES, recent=recent))
    assert m.arrivals and recent.hint(s) is None


def test_calibration_aircraft_is_no_arrival_and_unknown_operators_are_noted(tmp_path):
    # FCK2FT, King Air der Flugvermessung, tief und horizontal westlich von BER
    from flightpanel.issues import Issues
    s = state(icao="3cce71", cs="FCK2FT", lat=52.3239, lon=12.8735, alt=690, track=43, vrate=0.3,
              category="A1", actype="B350")
    cfg = make_cfg()
    unknown = Issues(Db(str(tmp_path / "i.db")))
    m = asyncio.run(build_model(cfg, [s], FakeAdsb(), NAMES, issues=unknown))
    assert m.arrivals and m.arrivals[0]["callsign"] == "FCK2FT"            # unbekannt: geraten
    assert "unknown_operator" in unknown.report()["counts"]                # und gemeldet
    names = {**NAMES, "FCK": {"name": "Flugvermessung", "iata": "", "airline": False,
                              "label": "prüft Landehilfen", "number": False}}
    m = asyncio.run(build_model(cfg, [s], FakeAdsb(), names))
    assert m.arrivals == [] and all(n["seq"] is None for n in m.nearby)


def test_operator_names_match():
    from flightpanel.issues import names_match
    assert names_match("Norwegian", "Norwegian Air Sweden AOC")
    assert names_match("SAS", "Scandinavian Airlines System")
    assert names_match("airBaltic", "Air Baltic")                 # Leerzeichen zählen nicht
    assert not names_match("Sundair", "City Airline")


def test_checked_adsbdb_names_are_not_reported_again(tmp_path):
    """Sundair heißt bei adsbdb noch City Airline. Einmal geprüft und in airlines.json
    vermerkt ("adsbdb"), meldet /issues das nicht bei jedem Flug wieder."""
    from flightpanel.airlines import note_operator
    from flightpanel.issues import Issues
    s = state(cs="SDR17RA")
    route = {"airline": "City Airline", "airline_icao": "SDR"}
    names = {"SDR": {"name": "Sundair", "iata": "SR", "airline": True, "label": "", "number": False}}
    issues = Issues(Db(str(tmp_path / "i.db")))
    note_operator(issues, s, route, names, True)
    assert "name_mismatch" in issues.report()["counts"]                   # ungeprüft: gemeldet
    issues.clear()
    names["SDR"]["adsbdb"] = "City Airline"
    note_operator(issues, s, route, names, True)
    assert issues.report()["counts"] == {}


def test_unknown_operator_gets_its_name_from_adsbdb():
    """Kennt adsbdb die Flugnummer nicht, aber den Betreiber (AWH: Aerowest GmbH), heißt
    der Flug nach dem Betreiber, auf dem Panel und in der Landefolge. Er bleibt ein
    Privatflieger, und das Rufzeichen wandert in die wechselnde Zeile."""
    lat, lon = destination(BER[0], BER[1], 69, 12)            # im Endanflug auf die 25
    s = state(icao="3cc24f", cs="AWH91J", lat=lat, lon=lon, alt=650, track=249, vrate=-3.5, speed=75,
              category="A2", actype="C560")
    adsb = FakeAdsb(airlines={"AWH": "Aerowest GmbH"})
    m = asyncio.run(build_model(make_cfg(), [s], adsb, NAMES))
    fl = m.flights[0]
    assert (fl.airline, fl.kind, fl.status) == ("Aerowest", "other", "ARR")
    assert [a["airline"] for a in m.arrivals] == ["Aerowest"]
    plain = asyncio.run(build_model(make_cfg(), [s], FakeAdsb(), NAMES))
    assert plain.flights[0].airline == "AWH91J"                 # ohne Betreibernamen wie bisher


def test_long_names_are_shortened_by_whole_words():
    """Nie mitten im Wort kürzen ("Copenhagen A"): Wörter von hinten weg, bis es passt."""
    from flightpanel.airlines import short_airline

    assert short_airline("Aerowest GmbH", "AWH", NAMES) == "Aerowest"
    assert short_airline("Copenhagen Airtaxi", "CAT", NAMES) == "Copenhagen"
    assert short_airline("Norwegian Air Sweden AOC", "NSZ", NAMES) == "Norwegian"
    assert short_airline("Redstar Aviation", "RHH", NAMES) == "Redstar"
    assert short_airline("Deutsche Lufthansa AG", "XYZ", NAMES) == "Lufthansa"
    assert short_airline("Scandinavian Airlines System", "XYZ", NAMES) == "Scandinavian"


def test_adsbdb_operator_lookup(tmp_path):
    """adsbdb /airline/<ICAO> antwortet mit einer Liste; unbekannt und Unsinn ergeben "".
    Beides kommt in den Cache, damit nicht jeder Abruf neu fragt."""
    from flightpanel.adsbdb import AdsbDb

    asked = []

    class Response:
        def __init__(self, status, body):
            self.status, self.body = status, body

        def raise_for_status(self):
            pass

        async def json(self):
            return self.body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class Session:
        def get(self, url, timeout=None):
            asked.append(url)
            if url.endswith("/airline/AWH"):
                return Response(200, {"response": [{"name": "Aerowest GmbH", "icao": "AWH", "iata": None}]})
            return Response(404, {"response": "unknown airline"})

    db = AdsbDb(Session(), "https://api.adsbdb.com/v0", Cache(Db(str(tmp_path / "c.db"))))

    async def run():
        return [await db.airline("AWH"), await db.airline("AWH"), await db.airline("ZZZ"), await db.airline("ZZZ"),
                await db.airline("../x")]

    assert asyncio.run(run()) == ["Aerowest GmbH", "Aerowest GmbH", "", "", ""]
    assert len(asked) == 2                                       # je Code einmal, Unsinn gar nicht


def test_panels_in_one_poll_count_each_issue_once(tmp_path):
    """Mehrere Panels bauen im selben Abruf ihr Modell (main.App._poll) mit einem gemeinsamen noted: Jede
    Auffälligkeit zählt einmal je Abruf, nicht einmal je Panel."""
    from flightpanel.issues import Issues
    issues = Issues(Db(str(tmp_path / "i.db")))
    fck = state(icao="3cce71", cs="FCK2FT", lat=52.3239, lon=12.8735, alt=690, track=43, vrate=0.3,
                category="A1", actype="B350")                                     # unbekannter Betreiber
    odd = state(icao="3c0002", cs="EZY77", lat=52.45, lon=13.45, alt=2000)       # Route passt nicht zur Position
    adsb = FakeAdsb({"EZY77": {"origin": "LIS", "dest": "MAD", "origin_pos": [38.77, -9.13],
                               "dest_pos": [40.47, -3.56], "airline": "easyJet", "airline_icao": "EZY"}})
    noted: set[str] = set()
    for cfg in (make_cfg(), make_cfg(home_lat=52.40, home_lon=13.30)):
        asyncio.run(build_model(cfg, [fck, odd], adsb, NAMES, issues=issues, noted=noted))
    assert issues.items["unknown_operator:FCK"]["seen"] == 1
    assert issues.items["route_implausible:EZY77"]["seen"] == 1
    assert issues.items["route_unknown:EZY"]["seen"] == 1
    asyncio.run(build_model(make_cfg(), [fck, odd], adsb, NAMES, issues=issues))     # der nächste Abruf: wieder
    assert issues.items["unknown_operator:FCK"]["seen"] == 2

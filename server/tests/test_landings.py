"""Wo Flüge ohne Route landen (landings.py): aufnehmen, verfolgen, auswerten. Nichts davon erreicht ein Panel."""

import asyncio
import json
import shutil
import time
from itertools import pairwise

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_sources import Response, Session

from conftest import BER, DATA, NAMES, FakeAdsb, make_cfg, make_db, state
from flightpanel.adsblol import AdsbFi, Paused
from flightpanel.airport import Recent
from flightpanel.build import build_model
from flightpanel.data import load_airports
from flightpanel.landings import AGAIN_S, GAP_S, GIVE_UP_S, GONE_S, MAX_OPEN, Gap, Landings
from flightpanel.main import App
from flightpanel.web import make_web_app

AIRPORTS = load_airports(DATA)
POS = {a.iata: (a.lat, a.lon) for a in AIRPORTS}
NOON = time.mktime((2026, 12, 20, 12, 0, 0, 0, 0, -1))
DAY = 24 * 3600


class Sky:
    """adsb.fi: antwortet mit dem, was gerade in states steht."""

    def __init__(self):
        self.states, self.asked, self.error = [], [], None

    async def fetch_hex(self, icaos):
        self.asked.append(icaos)
        if self.error:
            raise self.error
        return self.states


@pytest.fixture
def sky():
    return Sky()


@pytest.fixture
def land(tmp_path, sky):
    return Landings(make_db(tmp_path), sky, AIRPORTS)


def ask(land, sky, now, *states):
    sky.states = list(states)
    asyncio.run(land.ask(now))


def at(iata, **kw):
    lat, lon = POS[iata]
    return state(**{"icao": "a1", "cs": "EZY1", "lat": lat, "lon": lon, **kw})


def rows(land):
    return [(r["callsign"], r["origin"], r["dest"], r["how"]) for r in land.db.query("SELECT * FROM landings")]


def fly(land, sky, now, dest, cs="EZY1", gap=None):
    land.watch({"a1": gap or Gap(cs, "BER", "home")}, now)
    ask(land, sky, now + 3600, at(dest, cs=cs, alt=9000))
    ask(land, sky, now + 3720, at(dest, cs=cs, ground=True, alt=None))


def test_a_flight_is_followed_until_it_stands_at_an_airport(land, sky):
    fly(land, sky, NOON, "LIS")
    assert rows(land) == [("EZY1", "BER", "LIS", "ground")] and not land.open
    asyncio.run(land.ask(NOON + 4000))
    assert len(sky.asked) == 2                              # nichts offen: keine Anfrage


def test_a_landing_below_the_last_receiver_counts_as_low(land, sky):
    land.watch({"a1": Gap("EZY1")}, NOON)
    ask(land, sky, NOON + 600, at("LIS", alt=600, vrate=-4))
    ask(land, sky, NOON + 600 + GONE_S - 1)
    assert land.open                                        # noch nicht lange genug weg
    ask(land, sky, NOON + 600 + GONE_S + 1)
    assert rows(land) == [("EZY1", "", "LIS", "low")]


@pytest.mark.parametrize("last", [dict(alt=600, vrate=4), dict(alt=5000, vrate=-8), dict(alt=600, vrate=-4, lat=48.0,
                                                                                        lon=-20.0)])
def test_no_guess_without_a_low_descent_at_an_airport(land, sky, last):
    """Steigend, hoch oder über dem Meer verschwunden: weiter fragen, nach GIVE_UP_S ohne Ziel abschließen."""
    land.watch({"a1": Gap("EZY1", "BER", "home")}, NOON)
    ask(land, sky, NOON + 600, at("LIS", **last))
    ask(land, sky, NOON + 600 + GONE_S + 1)
    assert land.open and not rows(land)
    ask(land, sky, NOON + GIVE_UP_S + 1)
    assert rows(land) == [("EZY1", "BER", "", "")]


def test_a_missed_landing_is_not_mixed_up_with_the_next_flight(land, sky):
    """In der Luft unter anderem Callsign, oder nach langer Lücke irgendwo am Boden: Ziel offen."""
    land.watch({"a1": Gap("EZY1")}, NOON)
    ask(land, sky, NOON + 7200, at("LIS", cs="EZY2", alt=9000))
    land.watch({"a1": Gap("EZY3")}, NOON + 8000)
    ask(land, sky, NOON + 8000 + GAP_S + 1, at("LIS", cs="EZY4", ground=True))
    land.watch({"a1": Gap("EZY5")}, NOON + 20000)
    land.watch({"a1": Gap("EZY6")}, NOON + 30000)           # hier schon wieder unter neuem Callsign gesehen
    assert [r[:3] for r in rows(land)] == [("EZY1", "", ""), ("EZY3", "", ""), ("EZY5", "", "")]
    assert land.open["a1"].callsign == "EZY6"


def test_the_next_callsign_right_after_landing_is_fine(land, sky):
    land.watch({"a1": Gap("EZY1")}, NOON)
    ask(land, sky, NOON + 120, at("LIS", cs="EZY2", ground=True))
    assert rows(land) == [("EZY1", "", "LIS", "ground")]


def test_a_flight_back_to_its_origin_teaches_nothing(land, sky):
    fly(land, sky, NOON, "BER")
    assert rows(land) == [("EZY1", "BER", "", "")]


def test_a_landed_flight_is_not_taken_up_again_at_once(land, sky):
    """Das Modell zeigt ihn mitunter noch ein paar Sekunden in der Luft."""
    fly(land, sky, NOON, "LIS")
    land.watch({"a1": Gap("EZY1")}, NOON + 3730)
    assert not land.open
    land.watch({"a1": Gap("EZY1")}, NOON + 3720 + AGAIN_S)
    assert land.open


def test_the_origin_may_come_later_but_does_not_change(land):
    land.watch({"a1": Gap("EZY1", listed="LIS-MAD")}, NOON)
    land.watch({"a1": Gap("EZY1", "ORY", "track")}, NOON + 20)
    land.watch({"a1": Gap("EZY1", "CDG", "track")}, NOON + 40)
    o = land.open["a1"]
    assert (o.origin, o.origin_by, o.listed, o.since) == ("ORY", "track", "LIS-MAD", NOON)


def test_open_flights_are_limited_and_survive_a_restart(land, sky):
    land.watch({f"{i:06x}": Gap(f"EZY{i}") for i in range(MAX_OPEN + 5)}, NOON)
    land.save()
    again = Landings(land.db, sky, AIRPORTS)
    assert len(again.open) == MAX_OPEN and again.open == land.open
    land.db.state_set("landings_open", {"a1": {"nope": 1}})
    assert Landings(land.db, sky, AIRPORTS).open == {}


def test_an_error_keeps_the_flight_open(land, sky):
    land.watch({"a1": Gap("EZY1")}, NOON)
    sky.error = RuntimeError("HTTP 503")
    asyncio.run(land.ask(NOON + GIVE_UP_S + 1))
    assert land.open and "503" in land.last_error
    sky.error = Paused("Pause")
    asyncio.run(land.ask(NOON + 200))
    assert "503" in land.last_error                         # die Pause ist kein neuer Fehler


def test_report_confirms_only_what_repeats(land, sky):
    for day in range(2):
        fly(land, sky, NOON + day * DAY, "LIS")
        fly(land, sky, NOON + day * DAY + 20000, "LIS", "EZY2", Gap("EZY2", "ORY", "track"))
        fly(land, sky, NOON + day * DAY + 40000, ("LIS", "MAD")[day], "EZY3", Gap("EZY3", "BER", "home"))
        fly(land, sky, NOON + day * DAY + 60000, "LIS", "EZY4", Gap("EZY4"))
    fly(land, sky, NOON + 2 * DAY, "LIS", "EZY5")
    fly(land, sky, NOON + 2 * DAY + 8000, "LIS", "EZY5")     # zweimal am selben Tag ist ein Tag
    r = land.report()
    got = {(x["callsign"], x["dest"]): (x["confirmed"], x["shareable"]) for x in r["routes"]}
    assert got == {("EZY1", "LIS"): (True, True), ("EZY2", "LIS"): (True, False), ("EZY3", "LIS"): (False, True),
                   ("EZY3", "MAD"): (False, True), ("EZY4", "LIS"): (False, False), ("EZY5", "LIS"): (False, True)}
    assert (r["flights"], r["dest_found"], r["origin_and_dest"], r["confirmed"]) == (10, 10, 8, 2)
    assert r["since"] == "2026-12-20"
    json.dumps(r)
    assert land.forget(NOON + 400 * DAY) == 10 and land.report()["since"] is None


# ------------------------------------------------------------ build.py: Gap --
LISTED = {"origin": "BER", "dest": "LIS", "origin_pos": list(BER), "dest_pos": list(POS["LIS"]),
          "airline_icao": "EZY", "airline": "easyJet"}
WRONG = {**LISTED, "origin": "LIS", "dest": "MAD", "origin_pos": list(POS["LIS"]), "dest_pos": list(POS["MAD"])}


class Track:
    def __init__(self, iata):
        self.iata = iata

    async def origin(self, icao, cs):
        return {"origin": self.iata, "origin_pos": list(POS[self.iata])} if self.iata else {}


def gaps(route, track="", recent=None, **kw):
    found = {}
    s = state(icao="a1", cs=kw.pop("cs", "EZY1"), **{"lat": 52.5, "lon": 13.3, "track": 270.0, **kw})
    asyncio.run(build_model(make_cfg(), [s], FakeAdsb({"EZY1": route}), NAMES, origins=Track(track), recent=recent,
                            gaps=found))
    return found


def test_only_flights_without_a_fitting_route_become_gaps():
    assert gaps(LISTED) == {}
    assert gaps({}) == {"a1": Gap("EZY1")}
    assert gaps(WRONG) == {"a1": Gap("EZY1", listed="LIS-MAD")}
    assert gaps({}, cs="DEABC", category="A1") == {}         # privat
    assert gaps({}, cs="CHX31", category="A7") == {}         # Rettung


def test_the_origin_of_a_gap_says_where_it_comes_from():
    """Aus der Spur (OpenSky) bleibt es track, auch wenn eine unpassende Route zufällig denselben Start nennt. home nur
    nach einem beobachteten Start: Geraten wird aus Höhe und Steigrate, und das passt auch zu einem Nachbarplatz."""
    assert gaps(WRONG, "LIS") == {"a1": Gap("EZY1", "LIS", "track", "LIS-MAD")}
    assert gaps({}, alt=1200, vrate=8) == {"a1": Gap("EZY1")}
    recent = Recent()
    recent.update([], [{"icao24": "a1", "callsign": "EZY1"}], time.time())
    assert gaps({}, recent=recent) == {"a1": Gap("EZY1", "BER", "home")}


# ------------------------------------------------------------------ adsb.fi --
AC = {"hex": "a1", "flight": "EZY1 ", "lat": 52.4, "lon": 13.6, "alt_baro": "ground"}


def test_fetch_hex_asks_for_all_in_one_request():
    urls = []

    class Urls(Session):
        def get(self, url, **kw):
            urls.append(url)
            return super().get(url, **kw)

    fi = AdsbFi(Urls(Response(200, {"ac": [AC, {"hex": "b2"}]}), Response(200, {"ac": []}), Response(200, None),
                     Response(429)))
    fi.MIN_GAP_S = 0.0

    async def run():
        assert [(s.icao24, s.on_ground) for s in await fi.fetch_hex(["a1", "b2"])] == [("a1", True)]
        assert await fi.fetch_hex(["a1"]) == []
        with pytest.raises(RuntimeError, match="Flugzeugliste"):
            await fi.fetch_hex(["a1"])
        with pytest.raises(RuntimeError, match="429"):
            await fi.fetch_hex(["a1"])
        with pytest.raises(Paused):                          # und der Positionsabruf macht mit Pause
            await fi.fetch(52.4, 13.6, 80)

    asyncio.run(run())
    assert urls[0] == "https://opendata.adsb.fi/api/v2/icao/a1,b2" and len(urls) == 4
    assert fi.last_ok == 0 and fi.last_error is None         # der Zustand der Positionen bleibt unberührt


def test_simultaneous_requests_keep_their_distance():
    """Positionen und Landungen fragen aus zwei Schleifen: adsb.fi erlaubt eine Anfrage pro Sekunde."""
    times = []

    class Clock(Session):
        def get(self, url, **kw):
            times.append(time.monotonic())
            return super().get(url, **kw)

    fi = AdsbFi(Clock(*(Response(200, {"ac": []}) for _ in range(3))))
    fi.MIN_GAP_S = 0.1

    async def run():
        await asyncio.gather(fi.fetch_hex(["a1"]), fi.fetch(52.4, 13.6, 80), fi.fetch_hex(["b2"]))

    asyncio.run(run())
    assert all(b - a >= 0.09 for a, b in pairwise(times)) and len(times) == 3


# ------------------------------------------------------------------ Server --
def app_cfg(tmp_path, **kw):
    for name in ("airlines.json", "airports.json"):
        shutil.copy(f"{DATA}/{name}", tmp_path)
    return make_cfg(data_dir=str(tmp_path), metar=False, iss=False, logo_fetch=False, quiet_hours=(0, 0),
                    route_files=False, track_origin=False, **kw)


async def _poll(app, landings_fail=False):
    async def fetch(*a):
        return [state(icao="a1", cs="EZY1", lat=52.5, lon=13.3)]

    app.adsb, app.adsblol.fetch = FakeAdsb(), fetch
    if landings_fail:
        def broken(*a):
            raise RuntimeError("database is locked")
        app.landings.watch = broken
    await app.poll_once(NOON)
    return app.lan.model


def test_the_server_collects_and_the_panel_shows_the_same(tmp_path):
    async def run():
        shown = []
        for sub, kw in (("off", {}), ("on", {"learn_routes": True}), ("broken", {"learn_routes": True})):
            (tmp_path / sub).mkdir()
            app = App(app_cfg(tmp_path / sub, **kw), env={})
            client = TestClient(TestServer(make_web_app(app)))
            await client.start_server()
            try:
                shown.append((await _poll(app, sub == "broken")).flights)
                r = await client.get("/landings")
                assert r.status == (200 if kw else 404)
                if sub == "on":
                    assert (await r.json())["open"] == ["EZY1"]
                    app.save()
                    app.dream(time.time())
                    assert "landings_last_error" in app.health()
                    assert "a1" in app.db.state_get("landings_open")
            finally:
                await client.close()
                await app.session.close()
        assert shown[0] and shown[0] == shown[1] == shown[2]

    asyncio.run(run())

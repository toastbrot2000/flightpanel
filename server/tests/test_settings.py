"""Einstellungsseite (SETTINGS_PAGE=1): aus den Panel-Feldern in config.py gebaut, jeder Wert escaped, kein Skript und
kein Stil in der Seite. Speichern nur als JSON, von der Seite dieses Servers, geprüft wie panels set; das Panel
übernimmt es sofort, ohne Neustart. Ohne den Schalter gibt es die Seite nicht."""

import asyncio
import html
import json
import os
import re
from contextlib import asynccontextmanager

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_web import FOREIGN_PAGES, inline_free

from conftest import make_cfg
from flightpanel.cards import CARDS
from flightpanel.config import panel_fields
from flightpanel.main import App
from flightpanel.model import DisplayModel
from flightpanel.settings import HIDDEN
from flightpanel.web import SAMPLE_FLIGHTS, STATIC_DIR, make_web_app

HOST = "192.168.1.5:8080"           # so fragt der Browser den Server an (Host) ...
ORIGIN = f"http://{HOST}"           # ... und das ist dann der Origin seiner Seiten


@asynccontextmanager
async def page(tmp_path, settings_page=True, **kw):
    """Ein Server im Mock-Modus mit (oder ohne) Einstellungsseite und ein Client an seinem LAN-Port."""
    cfg = make_cfg(mock=True, data_dir=str(tmp_path), metar=False, iss=False, logo_fetch=False,
                   settings_page=settings_page, **kw)
    app = App(cfg, env={})
    client = TestClient(TestServer(make_web_app(app)))
    await client.start_server()
    try:
        yield app, client
    finally:
        await client.close()
        await app.session.close()


async def save(client, settings=None, origin=ORIGIN, content_type="application/json", body=None, host=HOST):
    """POST /settings, wie settings.js es schickt: {"settings": {NAME: Wert | None}} als JSON, an den Server unter
    host."""
    headers = {"Content-Type": content_type, "Host": host}
    if origin is not None:
        headers["Origin"] = origin
    data = body if body is not None else json.dumps({"settings": settings}).encode()
    return await client.post("/settings", data=data, headers=headers)


def stored(app: App) -> dict:
    return app.db.panel_get("home")["settings"]


def data(text: str, name: str) -> dict:
    """Ein data-Attribut des Formulars mit JSON, wie settings.js es liest."""
    return json.loads(html.unescape(re.search(rf'data-{name}="([^"]*)"', text)[1]))


def test_without_the_switch_there_is_no_page(tmp_path):
    async def run():
        async with page(tmp_path, settings_page=False) as (_app, client):
            for method, path in (("GET", "/settings"), ("POST", "/settings"), ("GET", "/static/settings.js"),
                                 ("GET", "/static/settings.css")):
                r = await client.request(method, path, headers={"Origin": ORIGIN, "Content-Type": "application/json"})
                assert r.status == 404, (method, path)
            assert "settings" not in await (await client.get("/")).text()

    asyncio.run(run())


def test_the_page_shows_every_panel_setting_and_every_card(tmp_path):
    async def run():
        async with page(tmp_path) as (_app, client):
            r = await client.get("/")
            text = await r.text()
            assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
            inline_free(text)
            for f in panel_fields():
                key = f.metadata["env"]
                n = 0 if f.metadata["owner"] or key in HIDDEN else 1        # was nur der Betreiber setzt, fehlt ganz
                assert text.count(f'data-key="{key}"') == text.count(f'id="row-{key}"') == n, key
            cards = [k for keys in re.findall(r'data-cards="([^"]*)"[^>]* checked>', text) for k in keys.split()]
            assert sorted(cards) == sorted(f"CARD_{c.id.upper()}" for c in CARDS)          # jede genau einmal, an
            assert data(text, "state") == {} and data(text, "defaults")["QUIET_HOURS"] == "00:00-06:30"
            assert "HOME_LAT" not in text and "52.52" not in text                           # nie Koordinaten
            assert 'name="layout-pick" value="C" checked>' in text                       # LAYOUT: Standard
            assert re.search(r'id="f-BLINK" data-key="BLINK"[^>]* checked>', text)        # BLINK: Standard an
            assert 'id="compass"' in text and 'href="/settings?setup=1"' in text           # Sichtfeld, Einrichtung
            for name, kind in (("settings.js", "text/javascript"), ("setup.js", "text/javascript"),
                               ("location.js", "text/javascript"), ("settings.css", "text/css")):
                r = await client.get(f"/static/{name}")
                assert r.status == 200 and r.headers["Content-Type"] == f"{kind}; charset=utf-8", name

    asyncio.run(run())


def test_stored_values_are_shown_and_escaped(tmp_path):
    async def run():
        async with page(tmp_path) as (app, client):
            app.db.panel_set_settings("home", {"HOME_LAT": "<script>alert(1)</script>", "VIEW_FROM": '110"><b>x',
                                               "LAYOUT": "b", "BLINK": "0", "CARD_PIGEON": "0", "CARD_PLANE": "0",
                                               "CARD_SUNSET": "0", "CARD_CLOCK": "1",
                                               "QUIET_HOURS": "<script>alert(2)</script>"})
            text = await (await client.get("/")).text()
            assert "<script>alert" not in text and "alert(1)" not in text                   # Koordinaten nie
            assert data(text, "state") == {"VIEW_FROM": '110"><b>x', "LAYOUT": "B", "BLINK": "0", "CARD_PIGEON": "0",
                                           "CARD_PLANE": "0", "CARD_SUNSET": "0",
                                           "QUIET_HOURS": "<script>alert(2)</script>"}
            assert 'value="110&quot;&gt;&lt;b&gt;x"' in text and '"><b>' not in text
            assert 'name="layout-pick" value="B" checked>' in text
            assert re.search(r'id="f-BLINK" data-key="BLINK"[^>]*">', text)            # aus
            on = {c: bool(re.search(rf'id="on-{c}"[^>]* checked>', text)) for c in ("pigeon", "sunrise", "clock")}
            assert on == {"pigeon": False, "sunrise": True, "clock": True}                  # teilweise an zählt als an

    asyncio.run(run())


def test_saving_applies_at_once_without_a_restart(tmp_path):
    async def run():
        async with page(tmp_path) as (app, client):
            home, stats = app.lan, app.lan.stats
            app.db.panel_set_settings("home", {"home_lat": "50.0", "BLINK": "1"})       # von Hand, klein geschrieben
            r = await save(client, {"HOME_LAT": " 52.45 ", "HOME_LON": "13.3", "VIEW_FROM": "110", "LAYOUT": "B",
                                    "CARD_PIGEON": "0", "CARD_CLOCK": None, "BLINK": None, "CALM": ""})
            assert r.status == 200 and await r.json() == {"ok": True}
            assert stored(app) == {"HOME_LAT": "52.45", "HOME_LON": "13.3", "VIEW_FROM": "110", "LAYOUT": "B",
                                   "CARD_PIGEON": "0"}
            cfg = app.lan.cfg
            assert (cfg.home_lat, cfg.home_lon, cfg.view_from, cfg.layout, cfg.cards_off) == (
                52.45, 13.3, 110, "B", {"pigeon"})
            assert app.lan is home and app.lan.stats is stats                         # dasselbe Panel, Album bleibt
            r = await save(client, {"VIEW_FROM": None, "CARD_PIGEON": None})
            assert r.status == 200 and stored(app) == {"HOME_LAT": "52.45", "HOME_LON": "13.3", "LAYOUT": "B"}
            assert app.lan.cfg.view_from == 0 and app.lan.cfg.cards_off == frozenset()

    asyncio.run(run())


@pytest.mark.parametrize("key", ["DATA_DIR", "OPENSKY_CLIENT_SECRET", "PUBLIC_PORT", "LAN_PANEL", "SETTINGS_PAGE",
                                 "LAN_HOSTS", "home_lat", " HOME_LAT", "CARD_", "CARD_NOPE", "card_pigeon",
                                 "CARD_pigeon"])
def test_what_is_no_panel_setting_is_refused_and_nothing_is_stored(tmp_path, key):
    async def run():
        async with page(tmp_path) as (app, client):
            app.db.panel_set_settings("home", {"HOME_LAT": "52.45"})
            r = await save(client, {"HOME_LON": "13.3", key: "1"})
            doc = await r.json()
            assert r.status == 400 and doc["error"] and doc["key"] is None
            assert stored(app) == {"HOME_LAT": "52.45"} and app.lan.cfg.home_lon == 13.40

    asyncio.run(run())


@pytest.mark.parametrize(("key", "raw", "part"), [
    ("HOME_LAT", "95", "erlaubt: -90 bis 90"),
    ("HOME_LAT", "52,52", "mit Punkt statt Komma: 52.52"),
    ("VIEW_MAX_KM", "weit", "keine Zahl"),
    ("PAGE_SECONDS", "0", "erlaubt: 1 bis 86400"),
    ("MAX_FLIGHTS", "2.5", "keine ganze Zahl"),
    ("QUIET_HOURS", "22 bis 6", "von-bis"),
    ("LAYOUT", "D", "möglich: A, B, C"),
    ("INFO_PAGES", "eta,wetter", "unbekannte Infoseite"),
    ("HOME_LAT", 52.5, "als Text"),
    ("BLINK", "1\x1b]0;titel\x07", "Steuerzeichen"),          # kam sonst roh in die Datenbank (panels show)
    ("CARD_PIGEON", "0\x9b2J", "Steuerzeichen"),
])
def test_a_bad_value_is_refused_next_to_its_field(tmp_path, key, raw, part):
    async def run():
        async with page(tmp_path) as (app, client):
            app.db.panel_set_settings("home", {"VIEW_FROM": "110"})
            r = await save(client, {"HOME_LON": "13.3", key: raw})
            doc = await r.json()
            assert r.status == 400 and doc["key"] == key and part in doc["error"], doc
            assert stored(app) == {"VIEW_FROM": "110"}

    asyncio.run(run())


def test_a_stored_value_that_no_longer_fits_is_named_too(tmp_path):
    """Steht von früher Unsinn in der Datenbank, zeigt das Speichern ihn an seinem Feld, statt still zu scheitern."""
    async def run():
        async with page(tmp_path) as (app, client):
            app.db.panel_set_settings("home", {"VIEW_TO": "999"})
            r = await save(client, {"HOME_LAT": "52.45"})
            assert r.status == 400 and (await r.json())["key"] == "VIEW_TO"
            assert (await save(client, {"HOME_LAT": "52.45", "VIEW_TO": None})).status == 200

    asyncio.run(run())


@pytest.mark.parametrize("body", [b"kein json", b"[]", b'{"settings": []}', b'{"settings": {}, "mehr": 1}',
                                  b'{"HOME_LAT": "1"}', b"\xff\xfe", b'"settings"', b'{"settings": null}',
                                  b"[" * 16000], ids=lambda b: repr(b[:30]))      # so tief: RecursionError
def test_anything_but_the_one_shape_is_refused(tmp_path, body):
    async def run():
        async with page(tmp_path) as (app, client):
            r = await save(client, body=body)
            assert r.status == 400 and (await r.json())["error"] and stored(app) == {}

    asyncio.run(run())


@pytest.mark.parametrize("origin", [None, "", "null", "https://evil.example.com", "http://nas.fritz.box:8080",
                                    "http://192.168.1.5.nip.io:8080"])
def test_saving_needs_an_origin_from_the_lan(tmp_path, origin):
    """Eine fremde Website im Browser im LAN darf keine Einstellungen schreiben; ohne Origin auch nicht (anders als
    /issues/clear: settings.js schickt immer einen)."""
    async def run():
        async with page(tmp_path) as (app, client):
            r = await save(client, {"HOME_LAT": "52.45"}, origin=origin)
            assert r.status == 403 and (await r.json())["error"] and stored(app) == {}

    asyncio.run(run())


def test_the_servers_own_pages_may_save_under_every_lan_name(tmp_path):
    async def run():
        async with page(tmp_path, lan_hosts=("nas.fritz.box",)) as (app, client):
            for host, origin in (("192.168.1.5:8080", "http://192.168.1.5:8080"), ("nas:8080", "http://nas:8080"),
                                 ("[::1]:8080", "http://[::1]:8080"), ("flightpanel.local", "https://flightpanel.local"),
                                 ("nas.internal:8080", "http://nas.internal:8080"), ("NAS:8080", "http://nas:8080"),
                                 ("nas.fritz.box:8080", "http://nas.fritz.box:8080")):
                assert (await save(client, {"HOME_LAT": "52.45"}, origin=origin, host=host)).status == 200, origin
            assert stored(app) == {"HOME_LAT": "52.45"}

    asyncio.run(run())


@pytest.mark.parametrize("origin", FOREIGN_PAGES)
def test_a_page_elsewhere_cannot_save(tmp_path, origin):
    """Auch nicht unter einer IP-Adresse oder von einem anderen Gerät im LAN: nur die Seite dieses Servers."""
    async def run():
        async with page(tmp_path) as (app, client):
            r = await save(client, {"HOME_LAT": "52.45"}, origin=origin)
            assert r.status == 403 and (await r.json())["error"] and stored(app) == {}
            assert (await save(client, {"HOME_LAT": "52.45"})).status == 200
            assert stored(app) == {"HOME_LAT": "52.45"}

    asyncio.run(run())


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data",
                                          "application/octet-stream", "application/json-patch+json"])
def test_saving_takes_json_only(tmp_path, content_type):
    """Ein Formular einer fremden Seite kommt als text/plain oder urlencoded, ohne Rückfrage des Browsers: nur JSON."""
    async def run():
        async with page(tmp_path) as (app, client):
            r = await save(client, {"HOME_LAT": "52.45"}, content_type=content_type)
            assert r.status == 415 and stored(app) == {}

    asyncio.run(run())


def test_too_much_is_refused_also_when_sent_in_pieces(tmp_path):
    async def run():
        async with page(tmp_path) as (app, client):
            r = await save(client, {"HOME_LAT": "1" * 17 * 1024})
            assert r.status == 413 and (await r.json())["error"] and stored(app) == {}

            async def pieces():                                         # ohne Content-Length (chunked)
                yield b'{"settings": {"INFO_PAGES": "'
                for _ in range(20):
                    yield b"eta," * 256
                yield b'eta"}}'

            r = await client.post("/settings", data=pieces(),
                                  headers={"Host": HOST, "Origin": ORIGIN, "Content-Type": "application/json"})
            assert r.status == 413 and stored(app) == {}
            assert (await save(client, {"HOME_LAT": " " * 16000 + "52.45"})).status == 200   # knapp unter 16 KB
            assert stored(app) == {"HOME_LAT": "52.45"}

    asyncio.run(run())


def test_the_scripts_never_write_html():
    """Callsigns und Typen kommen aus ADS-B, Fehlertexte enthalten, was jemand getippt hat: nur textContent."""
    for name in ("settings.js", "setup.js", "location.js", "preview.js"):
        with open(os.path.join(STATIC_DIR, name), encoding="utf-8") as f:
            js = f.read()
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            assert sink not in js, (name, sink)


def test_the_airport_is_set_by_the_owner_only(tmp_path):
    """AIRPORT, RUNWAY und CURFEW (Region) stellt nur der Betreiber mit panels set: Über die Seite könnte ein Freund
    sein Panel sonst irgendwohin legen (PANEL_MAX_KM umgehen) und dem Server je Panel einen eigenen Abruf aufzwingen.
    Die Seite zeigt sie nicht; ein Speichern mit ihnen wird abgelehnt, nichts wird gespeichert."""
    async def run():
        async with page(tmp_path) as (app, client):
            text = await (await client.get("/settings?all=1")).text()
            for key in ("AIRPORT", "RUNWAY", "CURFEW"):
                assert f'"{key}"' not in text and f'f-{key}"' not in text, key
            assert "panels set" not in text and " disabled" not in text
            for key, value in (("AIRPORT", "FMM"), ("RUNWAY", "240"), ("CURFEW", "00:00-05:00")):
                r = await save(client, {"HOME_LAT": "52.45", key: value})
                doc = await r.json()
                assert r.status == 400 and "panels set" in doc["error"] and doc["key"] is None, key
                assert stored(app) == {}

    asyncio.run(run())


def test_a_new_panel_starts_with_the_setup_until_place_and_view_are_known(tmp_path):
    """Ohne Standort oder Sichtfeld kommt die Einrichtung, danach die Einstellungen; ?setup=1 und ?all=1 wählen."""
    async def run():
        async with page(tmp_path) as (app, client):
            async def is_setup(path):
                r = await client.get(path)
                text = await r.text()
                assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
                inline_free(text)
                assert ('id="setup"' in text) != ('id="settings"' in text)
                assert ('id="settings"' in text) == (r.url.path == "/")              # weiter zur Seite des Panels
                return 'id="setup"' in text
            assert await is_setup("/settings") and not await is_setup("/settings?all=1")
            assert "Panel einrichten" in await (await client.get("/")).text()
            app.db.panel_set_settings("home", {"HOME_LAT": "47.73", "HOME_LON": "10.32"})    # Betreiber hat vorgesorgt
            text = await (await client.get("/settings")).text()
            assert 'data-place="1"' in text and 'data-view="0"' in text and "47.73" not in text
            r = await save(client, {"VIEW_FROM": "0", "VIEW_TO": "360", "CARD_PIGEON": "0"})  # rundum, wie setup.js
            assert r.status == 200
            assert stored(app) == {"HOME_LAT": "47.73", "HOME_LON": "10.32", "VIEW_FROM": "0", "VIEW_TO": "360",
                                   "CARD_PIGEON": "0"}
            assert not await is_setup("/settings") and await is_setup("/settings?setup=1")
            assert "Panel einrichten" not in await (await client.get("/")).text()

    asyncio.run(run())


def test_the_setup_switches_every_card_except_clock_and_emergency():
    from flightpanel.settings import ITEMS, _themes
    sky = [c for gid, _, _, items in ITEMS if gid == "sky" for _, _, cards in items for c in cards]
    text = _themes({f"CARD_{c.upper()}": "0" for c in [*sky, "pokedex"]})
    keys = [k for part in re.findall(r'data-cards="([^"]*)"', text) for k in part.split()]
    assert sorted(keys) == sorted(f"CARD_{c.id.upper()}" for c in CARDS if c.id not in ("clock", "alert"))
    on = {gid: bool(re.search(rf'aria-labelledby="theme-{gid}"[^>]* checked>', text)) for gid, *_ in ITEMS}
    assert on == {"airport": True, "air": True, "sky": False, "extras": True}


def test_one_distance_shows_what_is_in_force(tmp_path):
    """"Wie weit" ist RADIUS_KM; Werte von früher passen auf den Regler, für weitere Panels gilt ihre Grenze."""
    from flightpanel.config import Config
    from flightpanel.settings import render
    server = make_cfg(scan_radius_km=80)

    def slider(settings, remote=False):
        text = render(settings, Config.for_panel(server, settings, remote=remote), remote=remote)
        return re.search(r'data-key="RADIUS_KM" data-scan="(\S+)" min="5" max="(\S+)" step="(\S+)" value="(\S+)"',
                         text).groups()
    assert slider({}) == ("80", "80", "5", "40")
    assert slider({"RADIUS_KM": "33"}) == ("80", "80", "1", "33")
    assert slider({"RADIUS_KM": "120"}) == ("120", "120", "5", "120")
    assert slider({"RADIUS_KM": "35", "SCAN_RADIUS_KM": "50"}, remote=True) == ("50", "80", "5", "35")


def test_the_page_learns_what_the_panel_shows_and_who_is_around(tmp_path):
    async def run():
        async with page(tmp_path) as (app, client):
            app.db.panel_set_settings("home", {"HOME_LAT": "52.45", "HOME_LON": "13.3", "VIEW_FROM": "110"})

            async def showing():
                return (await (await client.get("/display.json")).json())["showing"]
            await client.get("/frame.png?card=clock")                           # nur eine Vorschau, zählt nicht
            assert await showing() is None
            app.lan.model = DisplayModel(empty=True)
            await client.get("/frame.png")
            assert set(await showing()) == {"card"}
            app.lan.model = DisplayModel(flights=list(SAMPLE_FLIGHTS))
            await client.get("/frame.png")
            assert (await showing())["flight"] in {f.icao24 for f in SAMPLE_FLIGHTS}

    asyncio.run(run())

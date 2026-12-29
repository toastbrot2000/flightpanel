"""Eigene Karten aus Dateien (custom.py): Format, Tage und Uhrzeiten, und dass sie sich vorher nirgends verraten."""

import asyncio
import json
import os
from datetime import datetime
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

from conftest import make_cfg
from flightpanel import custom
from flightpanel.cards import CARDS
from flightpanel.idle import IdleScreen
from flightpanel.main import App
from flightpanel.model import DisplayModel
from flightpanel.render import Renderer
from flightpanel.web import make_web_app

EXAMPLE = os.path.join(os.path.dirname(__file__), "..", "..", "docs", "examples", "custom", "moon-flight.json")
FLIGHT = {"days": "07-20", "hours": "08:00-22:00", "lands": "21:00", "distance_km": 1300, "line1": "↓ Demo Air",
          "line2": "{km} km", "line3": ["in {left}", "um {time}"], "landed": {"line2": "da"}}
MODEL = DisplayModel(source="test")


def ts(*args) -> float:
    return datetime(*args).timestamp()


def put(directory, name="demo", **changes):
    doc = {k: v for k, v in {**FLIGHT, **changes}.items() if v is not None}
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(str(directory), f"{name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f)
    return path


def left(screen, *when):
    s = screen.elapsed(ts(*when))
    return None if s is None else screen.lands * 60 - s


def test_days_hours_and_countdown(tmp_path):
    s = custom.load(put(tmp_path))
    assert left(s, 2026, 7, 20, 20, 0) == left(s, 2031, 7, 20, 20, 0) == 3600
    assert left(s, 2026, 7, 20, 7, 59) is left(s, 2026, 7, 20, 22, 0) is left(s, 2026, 7, 21, 12, 0) is None
    assert s.fill("{km} km, {left}, {time}", 3600) == "100 km, 60 min, 21:00"
    once = custom.load(put(tmp_path, days=["2026-07-20", "02-29"]))
    assert left(once, 2026, 7, 20, 20, 0) and left(once, 2027, 7, 20, 20, 0) is None and left(once, 2028, 2, 29, 9, 0)
    night = custom.load(put(tmp_path, hours="15:00-06:00", lands="00:30"))
    assert left(night, 2026, 7, 21, 0, 0) == 1800
    assert left(night, 2026, 7, 20, 5, 0) is left(night, 2026, 7, 21, 6, 0) is None


@pytest.mark.parametrize(("changes", "message"), [
    ({"days": None}, "days fehlt"), ({"days": "13-01"}, "days"), ({"days": []}, "days"), ({"days": [5]}, "days"),
    ({"hours": "8-22"}, "hours"), ({"hours": "08:00"}, "hours"), ({"hours": "08:00-25:00"}, "hours"),
    ({"lands": "23:00"}, "lands"), ({"lands": None}, "landed braucht lands"), ({"line4": "x"}, "unbekannt: line4"),
    ({"landed": {"days": "01-01"}}, "landed.days"), ({"landed": []}, "landed"), ({"line2": "{foo}"}, "{foo}"),
    ({"distance_km": None}, "{km}"), ({"distance_km": -1}, "distance_km"), ({"weight": True}, "weight"),
    ({"line1": None}, "line1 fehlt"), ({"line1": 5}, "line1"), ({"line3": [1]}, "line3"), ({"layout": "x"}, "layout"),
    ({"layout": "flyby"}, "line1"), ({"layout": "flyby", "line1": None}, "image fehlt"),
    ({"colors": {"line1": "mauve"}}, "mauve"), ({"colors": {"line9": "red"}}, "colors"),
    ({"during_traffic": "yes"}, "during_traffic"), ({"image": "../x.png"}, "image"), ({"image": "no.png"}, "no.png"),
    ({"image2": "ok.png"}, "image2"), ({"image": "wide.png"}, "32 x 32"), ({"image": "huge.png"}, "256 x 32"),
    ({"image": "text.png"}, "nicht lesbar"),
])
def test_mistakes_are_named(tmp_path, changes, message):
    for name, size in (("ok", (32, 32)), ("wide", (40, 10)), ("huge", (300, 10))):
        Image.new("RGBA", size, (200, 0, 0, 255)).save(tmp_path / f"{name}.png")
    (tmp_path / "text.png").write_text("kein Bild")
    with pytest.raises(ValueError) as e:
        custom.load(put(tmp_path, **changes))
    assert message in str(e.value)


def test_layouts_draw_and_landed_changes_the_picture(tmp_path):
    Image.new("RGBA", (30, 11), (200, 0, 0, 255)).save(tmp_path / "a.png")
    Image.new("RGBA", (30, 11), (0, 0, 200, 255)).save(tmp_path / "b.png")
    fly = {"layout": "flyby", "line1": None, "image": "a.png", "image2": "b.png"}
    cards = [custom.card(put(tmp_path)), custom.card(put(tmp_path, "fly", **fly))]
    idle = IdleScreen(make_cfg(), CARDS)
    idle.set_custom(cards)
    r = Renderer(make_cfg(), None, idle=idle)
    seen = set()
    for cid in ("custom_demo", "custom_fly"):
        for when in ((12, 0, 5), (12, 0, 10), (21, 30, 5)):
            img = r.render(MODEL, ts(2026, 7, 20, *when), card=cid)
            assert img.getbbox()
            seen.add(img.tobytes())
    assert len(seen) == 6


def test_a_custom_screen_is_picked_only_on_its_day(tmp_path):
    idle = IdleScreen(make_cfg(), CARDS)
    idle.set_custom([custom.card(put(tmp_path, weight=1000))])

    def shown(day):
        return {idle.draw(Image.new("RGB", (128, 32)), MODEL, ts(2026, 7, day, 12, 0) + 12 * i) for i in range(20)}

    assert "custom_demo" in shown(20) and "custom_demo" not in shown(19)
    idle.set_custom([])
    assert "custom_demo" not in idle.cards and "clock" in idle.cards


def with_app(tmp_path, check):
    """App mit zwei Panels, home und anna; eigene Karten liegen nur bei home, eine davon ist fehlerhaft."""
    put(tmp_path / "custom" / "home", "secret")
    put(tmp_path / "custom" / "home", "broken", days="nie")

    async def run():
        app = App(make_cfg(data_dir=str(tmp_path), mock=True, metar=False, iss=False, logo_fetch=False), env={})
        try:
            app.db.panel_add("anna", settings={})
            app._sync_panels()
            await check(app)
        finally:
            await app.session.close()

    asyncio.run(run())


def test_only_its_panel_gets_it_and_files_are_followed(tmp_path):
    async def check(app):
        assert "custom_secret" in app.lan.idle.cards and "custom_broken" not in app.lan.idle.cards
        assert "custom_secret" not in app.panels["anna"].idle.cards
        app.db.panel_set_settings("home", {"BLINK": "0"})               # neue Einstellungen: bleibt
        app._sync_panels()
        assert "custom_secret" in app.lan.idle.cards
        os.remove(tmp_path / "custom" / "home" / "secret.json")
        put(tmp_path / "custom" / "anna", "other")
        app._sync_panels()
        assert "custom_secret" not in app.lan.idle.cards and "custom_other" in app.panels["anna"].idle.cards

    with_app(tmp_path, check)


def test_it_does_not_give_itself_away(tmp_path, monkeypatch):
    before, day = ts(2026, 7, 19, 12, 0, 5), ts(2026, 7, 20, 12, 0, 5)

    def picture(idle, cid):
        img = Image.new("RGB", (128, 32))
        idle.draw(img, MODEL, before, force=cid, preview=True)
        return img.tobytes()

    async def check(app):
        assert picture(app.lan.idle, "custom_secret") == picture(app.lan.idle, "nope")      # wie eine falsche ID
        now = [before]
        monkeypatch.setattr("flightpanel.web.time", SimpleNamespace(time=lambda: now[0]))
        async with TestClient(TestServer(make_web_app(app))) as c:
            for path in ("/", "/?card=custom_secret", "/idle", "/display.json", "/health", "/issues"):
                assert "custom_" not in await (await c.get(path)).text(), path
            now[0] = day
            assert "custom_secret" in await (await c.get("/idle")).text()
            assert "custom_" not in await (await c.get("/")).text()

    with_app(tmp_path, check)


def test_commands(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    good = put(tmp_path / "custom" / "home")
    assert custom.main(["check"]) == 0
    put(tmp_path / "custom" / "home", "broken", days="nie")
    assert custom.main(["check"]) == 1 and "FEHLER: days" in capsys.readouterr().out
    out = str(tmp_path / "a.png")
    for path in (good, EXAMPLE, os.path.join(custom.BUNDLED, "santa.json")):
        assert custom.main(["preview", path, out]) == 0
        assert Image.open(out).size == (768, 192)
    assert custom.main(["preview", good, out, "--at", "23:00"]) == 2
    assert custom.main(["preview", os.path.join(custom.BUNDLED, "santa.json"), out, "--at", "01:00"]) == 0

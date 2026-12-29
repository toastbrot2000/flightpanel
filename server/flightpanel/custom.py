"""Eigene Karten für ein einzelnes Panel, ohne Code: Dateien in DATA_DIR/custom/<Panel>/*.json, dazu PNG-Bilder im
selben Ordner. Sie liegen nur auf dem eigenen Server, nie im Repository (data/custom/ steht in .gitignore). Das Format
beschreibt docs/custom-screens.md.

Eine eigene Karte ist ein erfundener Flug (layout flight: Bild links, drei Zeilen) oder ein Bild, das durchs Panel
fliegt (layout flyby), an festen Tagen, auf Wunsch mit Landezeit. Sie läuft im Leerlauf wie jede andere Karte, nach
echten Flügen. Bis sie dran ist, verrät sie sich nirgends: kein Eintrag in den Einstellungen, in der Vorschau, in /idle
oder unter /frame.png?card= (Card.listed). Darum gibt es zum Ansehen diese Befehle:

  python -m flightpanel.custom check                      alle Dateien in DATA_DIR/custom prüfen
  python -m flightpanel.custom preview <datei> <bild.png> [--at HH:MM]

Neue, geänderte und gelöschte Dateien gelten spätestens nach einer Minute (main.App._sync_panels).
Eine fehlerhafte Datei steht im Log und bleibt weg, die anderen gelten.

Im selben Format liegen mitgelieferte Karten in screens/ (Weihnachten): Sie gelten für jedes Panel, stehen in
cards/__init__.py und in den Einstellungen wie jede andere und sind zugleich das Beispiel zum Abschauen."""

import argparse
import glob
import json
import logging
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta

from PIL import Image

from .colors import ARR_C, CYAN, DEP_C, GOLD, INFO, MUTED, NAME, OVF_C, PINK, RED, Color
from .config import Config
from .draw import ROW1, ROW2, ROW3, headline, km, line, minutes, right
from .fonts import FONT_MID
from .idle import Card, Ctx, Hit, IdleScreen
from .logo_image import placeholder_logo

log = logging.getLogger("custom")

BUNDLED = os.path.join(os.path.dirname(__file__), "screens")
PREFIX = "custom_"                      # Karten-ID: custom_<Dateiname ohne .json>
STEM = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
COLORS = {"amber": ARR_C, "green": DEP_C, "blue": OVF_C, "light": INFO, "grey": MUTED, "red": RED, "gold": GOLD,
          "cyan": CYAN, "pink": PINK}
ARROWS = {"↓": ARR_C, "↑": DEP_C, "→": OVF_C}
SIDE = 32                               # Bild links bei layout flight, wie ein Logo
MAX_W = 256                             # breiter fliegt kein Bild sinnvoll durch
FACE = ("image", "image2", "line1", "line2", "line2_right", "line3", "colors")        # was landed ersetzen kann
KEYS = {"layout", "days", "hours", "lands", "distance_km", "weight", "during_traffic", "landed", *FACE}
PLACEHOLDER = re.compile(r"\{(\w*)\}")
DAY_MIN = 24 * 60


@dataclass(frozen=True)
class Face:
    """Was zu sehen ist, vor oder nach der Landung."""
    image: Image.Image | None
    image2: Image.Image | None      # im Blinktakt im Wechsel mit image
    line1: str
    line2: str
    line2_right: str
    line3: tuple[str, ...]
    colors: dict[str, Color]


@dataclass(frozen=True)
class Screen:
    layout: str                                     # flight oder flyby
    days: frozenset[tuple[int | None, int, int]]    # (Jahr oder None für jedes, Monat, Tag)
    start: int                                      # Minuten seit Mitternacht des Tages; end und lands dürfen
    end: int                                        # in den nächsten Tag reichen (über 24 * 60)
    lands: int | None
    distance_km: float
    weight: float
    tier: int
    face: Face
    landed: Face

    def elapsed(self, now: float) -> float | None:
        """Sekunden seit Mitternacht des Tages, zu dem die Karte gerade läuft (nach Mitternacht über 24 h); None, wenn
        sie nicht dran ist."""
        t = datetime.fromtimestamp(now)
        for back in (0, 1):
            d = t - timedelta(days=back)
            s = back * DAY_MIN * 60 + t.hour * 3600 + t.minute * 60 + t.second + t.microsecond / 1e6
            if ({(None, d.month, d.day), (d.year, d.month, d.day)} & self.days
                    and self.start * 60 <= s < self.end * 60):
                return s
        return None

    def cond(self, ctx: Ctx) -> Hit | None:
        s = self.elapsed(ctx.now)
        if s is None:
            return None
        return Hit({"left_s": None if self.lands is None else max(0.0, self.lands * 60 - s)}, weight=self.weight)

    def demo(self, ctx: Ctx) -> dict:
        """Kurz nach dem Start, für die Vorschau einer mitgelieferten Karte."""
        return {"left_s": None if self.lands is None else (self.lands - self.start) * 60}

    def fill(self, text: str, left: float | None) -> str:
        if left is None:
            return text
        values = {"km": km(self.distance_km * left / (60 * (self.lands - self.start))), "left": minutes(left),
                  "time": f"{self.lands // 60 % 24:02d}:{self.lands % 60:02d}"}
        return PLACEHOLDER.sub(lambda m: values[m[1]], text)

    def draw(self, img: Image.Image, ctx: Ctx, d: dict, t_in: float, f: float) -> None:
        left = d["left_s"]
        face = self.landed if left == 0 else self.face
        x0 = 0
        pic = face.image if ctx.blink_on else face.image2 or face.image
        if self.layout == "flight":
            x0 = SIDE + 2
            pic = pic or placeholder_logo(SIDE).convert("RGBA")
            _paste(img, pic, (SIDE - pic.width) // 2, (SIDE - pic.height) // 2, f)
            first = self.fill(face.line1, left)
            headline(img, x0, ROW1, first, face.colors.get("line1", NAME), f, img.width - x0,
                     lead=ARROWS.get(first.split(" ", 1)[0]))
        elif pic is not None:
            share = t_in / max(1.0, ctx.cfg.idle_seconds)
            _paste(img, pic, int(-pic.width + (img.width + pic.width) * share), (_free(face) - pic.height + 1) // 2, f)
        tail = self.fill(face.line2_right, left)
        tw = FONT_MID.text_width(tail) + 6 if tail else 0
        line(img, x0, ROW2, self.fill(face.line2, left), face.colors.get("line2", INFO), f, img.width - x0 - tw)
        if tail:
            right(img, FONT_MID, ROW2, tail, face.colors.get("line2_right", MUTED), f)
        if face.line3:                  # nach der Uhr, nicht ab Beginn der Scheibe: So kommen auch viele Seiten dran
            page = face.line3[int(ctx.now // max(1, ctx.cfg.page_seconds)) % len(face.line3)]
            line(img, x0, ROW3, self.fill(page, left), face.colors.get("line3", INFO), f)


def _free(face: Face) -> int:
    """Zeilen über dem Text, in denen das Bild bei layout flyby fliegt."""
    return ROW2 - 1 if face.line2 or face.line2_right else ROW3 - 1 if face.line3 else SIDE


def _paste(img: Image.Image, pic: Image.Image, x: int, y: int, f: float) -> None:
    """Ein RGBA-Bild, gedimmt; am Rand abgeschnitten."""
    rgb = pic.convert("RGB")
    img.paste(rgb if f >= 1 else rgb.point(lambda v: int(v * f)), (x, y), pic.getchannel("A"))


# ------------------------------------------------------------------------------------------------- Lesen --
def _text(doc: dict, key: str) -> str:
    v = doc.get(key, "")
    if not isinstance(v, str):
        raise ValueError(f"{key}: Text in Anführungszeichen erwartet")
    return v


def _clock(key: str, s: str) -> int:
    m = re.fullmatch(r"(\d{1,2}):(\d\d)", s.strip())
    v = int(m[1]) * 60 + int(m[2]) if m and int(m[2]) < 60 else DAY_MIN + 1
    if v > DAY_MIN:
        raise ValueError(f"{key}: erwartet eine Uhrzeit wie 15:30, nicht {s!r}")
    return v


def _hours(s: str) -> tuple[int, int]:
    a, sep, b = s.partition("-")
    if not sep:
        raise ValueError("hours: erwartet von-bis, etwa 08:00-22:00")
    start, end = _clock("hours", a), _clock("hours", b)
    return start, end if end > start else end + DAY_MIN         # über Mitternacht: gehört zum ersten Tag


def _days(v) -> frozenset:
    out = set()
    for s in v if isinstance(v, list) else [v]:
        m = re.fullmatch(r"(?:(\d{4})-)?(\d\d)-(\d\d)", s) if isinstance(s, str) else None
        try:
            datetime(int(m[1] or 2000), int(m[2]), int(m[3]))       # 2000: ein Schaltjahr, 02-29 gilt
        except (TypeError, ValueError):
            raise ValueError(f"days: erwartet MM-TT oder JJJJ-MM-TT, nicht {s!r}") from None
        out.add((int(m[1]) if m[1] else None, int(m[2]), int(m[3])))
    if not out:
        raise ValueError("days: mindestens ein Tag")
    return frozenset(out)


def _number(doc: dict, key: str, default: float) -> float:
    v = doc.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v < 1e6:
        raise ValueError(f"{key}: erwartet eine Zahl über 0")
    return float(v)


def _image(directory: str, name: str) -> Image.Image | None:
    """Ein PNG aus dem Ordner der Karte. Die Größe steht im Kopf der Datei und wird vor dem Entpacken geprüft."""
    if not name:
        return None
    if name != os.path.basename(name) or "\\" in name:
        raise ValueError("image: nur ein Dateiname aus demselben Ordner")
    try:
        with Image.open(os.path.join(directory, name), formats=("PNG",)) as im:
            if im.width > MAX_W or im.height > SIDE:
                raise ValueError(f"image: {name} ist {im.width} x {im.height}, höchstens {MAX_W} x {SIDE} Pixel")
            return im.convert("RGBA")
    except (OSError, SyntaxError) as e:
        raise ValueError(f"image: {name} nicht lesbar ({type(e).__name__})") from None


def _face(doc: dict, directory: str, layout: str, places: set[str]) -> Face:
    pages = doc.get("line3", [])
    pages = [pages] if isinstance(pages, str) else pages
    if not isinstance(pages, list) or not all(isinstance(p, str) for p in pages):
        raise ValueError("line3: ein Text oder eine Liste von Texten")
    colors = doc.get("colors", {})
    if not isinstance(colors, dict) or not colors.keys() <= {"line1", "line2", "line2_right", "line3"}:
        raise ValueError("colors: erwartet {\"line1\": Farbe, …} für line1, line2, line2_right, line3")
    for c in colors.values():
        if not isinstance(c, str) or c not in COLORS:
            raise ValueError(f"colors: {c!r} gibt es nicht; möglich: {', '.join(COLORS)}")
    face = Face(_image(directory, _text(doc, "image")), _image(directory, _text(doc, "image2")), _text(doc, "line1"),
                _text(doc, "line2"), _text(doc, "line2_right"), tuple(pages), {k: COLORS[c] for k, c in colors.items()})
    if face.image2 and (face.image is None or face.image.size != face.image2.size):
        raise ValueError("image2: braucht image in derselben Größe")
    for text in (face.line1, face.line2, face.line2_right, *face.line3):
        for name in PLACEHOLDER.findall(text):
            if name not in places:
                raise ValueError(f"{{{name}}} geht hier nicht; möglich: "
                                 + (", ".join(f"{{{p}}}" for p in sorted(places)) or "nichts ohne lands"))
    if layout == "flight":
        if not face.line1:
            raise ValueError("line1 fehlt")
        if face.image and face.image.width > SIDE:
            raise ValueError(f"image: bei layout flight höchstens {SIDE} x {SIDE} Pixel")
    else:
        if face.line1:
            raise ValueError("line1: bei layout flyby fliegt dort das Bild; line2 und line3 gehen")
        if face.image is None:
            raise ValueError("image fehlt: bei layout flyby fliegt ein Bild durch")
        if face.image.height > _free(face):
            raise ValueError(f"image: neben diesem Text höchstens {_free(face)} Pixel hoch")
    return face


def load(path: str) -> Screen:
    """Eine Datei lesen und ganz prüfen; ValueError sagt, was nicht passt. Schlüssel mit _ am Anfang sind Notizen."""
    if not STEM.fullmatch(os.path.basename(path).removesuffix(".json")):
        raise ValueError("Dateiname: nur Kleinbuchstaben, Ziffern, - und _, höchstens 32 Zeichen, dann .json")
    try:
        with open(path, encoding="utf-8-sig") as fh:        # -sig: Editoren unter Windows schreiben gern ein BOM
            doc = json.load(fh)
    except (OSError, ValueError, RecursionError) as e:
        raise ValueError(f"kein lesbares JSON ({e})") from None
    if not isinstance(doc, dict):
        raise ValueError("erwartet ein JSON-Objekt { … }")
    doc = {k: v for k, v in doc.items() if not k.startswith("_")}
    landed = doc.get("landed", {})
    if not isinstance(landed, dict):
        raise ValueError("landed: erwartet ein Objekt { … }")
    unknown = sorted(doc.keys() - KEYS) + [f"landed.{k}" for k in sorted(landed.keys() - set(FACE))]
    if unknown:
        raise ValueError(f"unbekannt: {', '.join(unknown)}")
    layout = doc.get("layout", "flight")
    if layout not in ("flight", "flyby"):
        raise ValueError("layout: flight oder flyby")
    if "days" not in doc:
        raise ValueError("days fehlt")
    start, end = _hours(_text(doc, "hours") or "00:00-24:00")
    lands = _clock("lands", _text(doc, "lands")) if "lands" in doc else None
    if lands is not None and lands <= start:
        lands += DAY_MIN
    if lands is not None and not start < lands <= end:
        raise ValueError("lands: muss innerhalb von hours liegen")
    if lands is None and landed:
        raise ValueError("landed braucht lands")
    traffic = doc.get("during_traffic", False)
    if not isinstance(traffic, bool):
        raise ValueError("during_traffic: true oder false")
    places = set() if lands is None else {"left", "time"} | ({"km"} if "distance_km" in doc else set())
    directory = os.path.dirname(path)
    return Screen(layout=layout, days=_days(doc["days"]), start=start, end=end, lands=lands,
                  distance_km=_number(doc, "distance_km", 1), weight=_number(doc, "weight", 3),
                  tier=2 if traffic else 3, face=_face(doc, directory, layout, places),
                  landed=_face({**doc, **landed}, directory, layout, places))


def card(path: str) -> Card:
    s = load(path)
    return Card(PREFIX + os.path.basename(path).removesuffix(".json"), s.cond, s.draw, weight=s.weight, tier=s.tier,
                group="eigene", listed=False)


def bundled(cid: str, **kw) -> Card:
    """Eine mitgelieferte Karte aus screens/, in demselben Format, für cards/__init__.py."""
    s = load(os.path.join(BUNDLED, f"{cid}.json"))
    return Card(cid, s.cond, s.draw, weight=s.weight, tier=s.tier, demo=s.demo, **kw)


class CustomCards:
    """Die eigenen Karten eines Panels. changed() schaut nach, ob sich im Ordner etwas getan hat."""

    def __init__(self, data_dir: str, pid: str):
        self.dir = os.path.join(data_dir, "custom", pid)
        self.cards: list[Card] = []
        self._seen: tuple = ()

    def _files(self) -> tuple:
        try:
            with os.scandir(self.dir) as it:
                return tuple(sorted((e.name, e.stat().st_mtime_ns, e.stat().st_size) for e in it
                                    if e.name.endswith((".json", ".png"))))
        except FileNotFoundError:
            return ()
        except OSError as e:
            log.warning("Eigene Karten in %s nicht lesbar: %s", self.dir, e)
            return ()

    def changed(self) -> bool:
        """Neu gelesen? Eine fehlerhafte Datei steht einmal im Log und bleibt weg, bis sie sich ändert."""
        files = self._files()
        if files == self._seen:
            return False
        self._seen, self.cards = files, []
        for name, *_ in files:
            if name.endswith(".json"):
                try:
                    self.cards.append(card(os.path.join(self.dir, name)))
                except Exception as e:          # eine Datei von Hand: sie darf nie das Panel kosten
                    log.warning("Eigene Karte %s übergangen: %s", os.path.join(self.dir, name), e)
        log.info("%d eigene Karten aus %s", len(self.cards), self.dir)
        return True


# ----------------------------------------------------------------------------------------------- Befehle --
def cmd_check(args) -> int:
    root = os.path.join(Config.from_env().data_dir, "custom")
    paths = sorted(glob.glob(os.path.join(root, "*", "*.json")))
    bad = 0
    for path in paths:
        try:
            load(path)
            note = "ok"
        except ValueError as e:
            note, bad = f"FEHLER: {e}", bad + 1
        print(f"{os.path.relpath(path, root)}: {note}")
    if not paths:
        print(f"keine Dateien in {root}/<Panel>/")
    return 1 if bad else 0


def cmd_preview(args) -> int:
    from .model import DisplayModel
    from .render import Renderer
    c = card(args.file)
    s = load(args.file)
    minute = _clock("--at", args.at) if args.at else (s.start + (s.end if s.lands is None else s.lands)) // 2
    year, month, day = min(s.days, key=lambda d: d[1:])
    if year is None:                    # irgendein Jahr, in dem es den Tag gibt
        year = 2028
    cfg = Config()
    if args.at and minute < s.start and s.end > DAY_MIN:
        minute += DAY_MIN               # nach Mitternacht
    now = (datetime(year, month, day, second=cfg.idle_seconds // 2) + timedelta(minutes=minute)).timestamp()
    if s.elapsed(now) is None:
        raise ValueError("Zu dieser Uhrzeit ist die Karte nicht dran (hours)")
    r = Renderer(cfg, None, idle=IdleScreen(cfg, [c]))
    with open(args.out, "wb") as fh:
        fh.write(r.png(r.render(DisplayModel(source="preview"), now, card=c.id)))
    print(args.out)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m flightpanel.custom", description="Eigene Karten prüfen und ansehen")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check").set_defaults(run=cmd_check)
    p = sub.add_parser("preview")
    p.add_argument("file")
    p.add_argument("out")
    p.add_argument("--at", metavar="HH:MM")
    p.set_defaults(run=cmd_preview)
    args = ap.parse_args(argv)
    try:
        return args.run(args)
    except (ValueError, OSError) as e:
        print(f"Fehler: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

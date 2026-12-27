"""Display-Modell -> 128x32-Bild -> Frame-Bytes für den ESP32 / PNG für den Browser.

Was gezeigt wird (render): Notfall-Squawk vor allem, dann um Mitternacht an
Neujahr ein paar Minuten Feuerwerk, auch in der Ruhezeit, dann Flüge im Sichtfeld
(Airlines und Privatflieger, Hubschrauber, Polizei, Militär), sonst Leerlauf-Karten
(idle.py, cards/).

Layouts für Flüge (LAYOUT in .env):
  C    Logo links (32 x 32), rechts drei Zeilen: Name, Route + Typ, wechselnde Info.
       Ohne Logo steht dort ein graues Symbol: Flugzeug bei Airlines, Kleinflugzeug
       oder Hubschrauber bei Privatfliegern. Text und Himmelspunkte bleiben im
       Wechsel, wo sie sind.
  A    ohne Logo, drei Zeilen über die ganze Breite (Name + Callsign, Route, Info)
  B    zwei Flüge, je eine Zeile

Bei mehreren Flügen wechseln A und C nach jedem Durchlauf der Infozeilen zum
nächsten Flug, in der Reihenfolge der Himmelspunkte: Landende in Landefolge zuerst.
Sind mindestens zwei im Sichtfeld, zeigen die Punkte, welcher gerade dran ist."""

import io
from dataclasses import dataclass, field, replace
from datetime import datetime

from PIL import Image

from . import planes
from .aircraft import route_with_cities, second_line, shown_elsewhere
from .cards import CARDS, fun
from .colors import CLOCK, GOLD, INFO, MUTED, NAME, dim
from .config import DEFAULT_PAGES, Config
from .draw import ROW1, ROW2, ROW3, STATUS_COLORS, headline, line, right, status_glyph
from .fonts import FONT_BIG, FONT_MID, FONT_SMALL
from .geo import kompass
from .idle import IdleScreen
from .logo_image import helicopter_logo, placeholder_logo, small_plane_logo
from .logos import LogoStore
from .model import DisplayModel, Flight

PROTO_VERSION = 1       # Byte 0 von /frame, muss zur Firmware passen
STALE_FACTOR = 0.4      # so hell bei alten Daten

# Himmelspunkte: ein Punkt pro Flug im Wechsel, der im Sichtfeld ist, in Lesereihenfolge:
# links landet zuerst, dann die Landefolge, danach der Rest; der gezeigte leuchtet.
# Dann wird das Logo kleiner.
DOT, DOT_PITCH, MAX_DOTS = 3, 5, 6
DOT_DIM = 0.3
RARE_DOT_DIM = 0.6          # goldener Punkt (selten) heller, sonst abgedunkelt wie Amber
LOGO_COL = 32           # Logospalte, Logo bündig in der Ecke
LOGO_WITH_DOTS = 28     # mit Himmelspunkten darunter (3 px Punkte, 1 px Abstand)


def alt_text(f: Flight) -> str:
    if f.alt_ft is None:
        return ""
    if f.alt_ft >= 18000:
        return f"FL{f.alt_ft // 100}"
    return f"{(f.alt_ft // 100) * 100}ft"


def info_pages(f: Flight, hide_callsign: bool = False, which: tuple[str, ...] = DEFAULT_PAGES) -> list[str]:
    """Die Zeilen, die unten durchwechseln (max. ~15 Zeichen bei 94 px), in der
    Reihenfolge von which (INFO_PAGES in .env): eta "landet in ~7 min", type der
    Flugzeugtyp in Worten, wenn planes.py ihn kennt, alt Höhe und Tempo, dist
    Entfernung, Richtung und Kurs, callsign. Fehlende Daten lassen die Seite weg;
    das Rufzeichen auch, wenn es schon oben steht (nichts doppelt)."""
    pages: list[str] = []
    for page in which:
        if page == "eta" and f.land_eta_s is not None:
            pages.append("landet gleich" if f.land_eta_s < 60
                         else f"landet in ~{max(1, round(f.land_eta_s / 60))} min")
        elif page == "type" and planes.name(f.actype):
            pages.append(planes.name(f.actype))
        elif page == "alt" and f.alt_ft is not None:
            vr = "↑" if (f.vrate_fpm or 0) > 300 else "↓" if (f.vrate_fpm or 0) < -300 else ""
            spd = f" {f.speed_kt}kt" if f.speed_kt is not None else ""
            pages.append(f"{alt_text(f)}{vr}{spd}")
        elif page == "dist":
            trk = f" Kurs {kompass(f.track)}" if f.track is not None else ""
            pages.append(f"{int(f.dist_km)}km {kompass(f.bearing)}{trk}")
        elif page == "callsign" and not hide_callsign:
            pages.append(f.callsign)
    return pages or [""]


def type_icon(fl: Flight, side: int) -> Image.Image:
    """Statt Logo: bei Airlines das graue Flugzeug, sonst Kleinflugzeug oder Hubschrauber."""
    if fl.kind == "airline":
        return placeholder_logo(side)
    return helicopter_logo(side) if fl.rotorcraft else small_plane_logo(side)


def type_width(fl: Flight, line2: str, avail: int, pages: tuple[str, ...]) -> int:
    """Platz für den Typcode rechts in Zeile 2, oder 0, wenn er nicht neben die Zeile passt oder der Typ unten in
    Worten kommt (nichts doppelt)."""
    tw = type_code_width(fl, pages)
    return tw if FONT_MID.text_width(line2) + tw <= avail else 0


def type_code_width(fl: Flight, pages: tuple[str, ...]) -> int:
    """So breit wäre der Typcode samt Abstand; 0, wenn es keinen gibt oder unten der Name kommt."""
    if not fl.actype or ("type" in pages and planes.name(fl.actype)):
        return 0
    return FONT_MID.text_width(fl.actype) + 6


@dataclass
class Rotation:
    """Welcher Flug im Wechsel gerade dran ist, seit wann und in welcher Reihenfolge.
    Panel und Vorschau mit anderem Layout teilen sich eine und zeigen denselben Flug."""
    shown: str = ""                                        # icao24
    since: float = 0.0
    order: list[str] = field(default_factory=list)


class Renderer:
    def __init__(self, cfg: Config, logos: LogoStore, idle: IdleScreen | None = None,
                 rotation: Rotation | None = None, cities: dict[str, str] | None = None):
        """cities: data.load_cities, für die Strecke mit Städten (CITY_NAMES)."""
        self.cfg = cfg
        self.cities = cities or {}
        self.logos = logos
        self._grid_cache: dict[int, Image.Image] = {}
        self.idle = idle if idle is not None else IdleScreen(cfg, CARDS, logos=logos)
        self.rotation = rotation if rotation is not None else Rotation()
        # was das letzte Bild war: {"flight": icao24}, {"card": id} oder {} (dunkel); None: noch keins gerechnet
        self.showing: dict[str, str] | None = None

    # ---------------------------------------------------------------- API --
    def render(self, model: DisplayModel, now: float, card: str | None = None) -> Image.Image:
        """Notfall-Squawk vor allem; dann das Feuerwerk in den ersten Minuten des Jahres;
        dann Flüge; sonst Leerlauf-Karten. card erzwingt eine Leerlauf-Karte (Vorschau)."""
        img = Image.new("RGB", (self.cfg.width, self.cfg.height), (0, 0, 0))
        f = STALE_FACTOR if model.stale else 1.0

        if card:
            self.idle.draw(img, model, now, f, force=card, preview=True)
            return img
        if model.alert and not model.stale and self.idle.enabled("alert"):
            self._shows_card(self.idle.draw(img, model, now, f, force="alert"))
            return img
        if self.new_year(now):
            self._shows_card(self.idle.draw(img, model, now, 1.0, force="fireworks"))     # braucht keine Flugdaten
            return img
        if model.empty or not model.flights:
            self._shows_card(self.idle.draw(img, model, now, f))
            return img

        if model.source not in ("none", "startup"):         # nicht die Beispielflüge der Webseite
            self.idle.active_at = now
        if self.cfg.layout == "B":
            self._layout_b(img, model, now, f)
            self.showing = {"flight": model.flights[0].icao24}
            return img
        fl, page = self._pick(model, now)
        self.draw_flight(img, model, fl, page, f, now - model.generated_at)
        self.showing = {"flight": fl.icao24}
        return img

    def _shows_card(self, cid: str | None) -> None:
        self.showing = {"card": cid} if cid else {}

    def draw_flight(self, img: Image.Image, model: DisplayModel, fl: Flight, page: int, f: float,
                    age_s: float = 0) -> None:
        """Ein Flug in Layout C oder A; B zeigt einzelne Flüge wie C. age_s: Alter der Daten; die Landezeit zählt damit
        zwischen zwei Abrufen weiter, wie auf den Leerlauf-Karten."""
        dots = self._sky_dots(model, fl)
        if fl.land_eta_s is not None:
            fl = replace(fl, land_eta_s=max(0, round(fl.land_eta_s - max(0.0, age_s))))
        if self.cfg.layout == "A":
            self._layout_a(img, fl, page, f, dots)
        else:
            self._layout_c(img, fl, page, self.logos.get(fl.airline_iata, fl.airline_icao), f, dots)

    def new_year(self, now: float) -> bool:
        """Mitternacht an Neujahr: ein paar Minuten Feuerwerk, vor Flügen und in der Ruhezeit."""
        return fun.new_year(now) and self.idle.enabled("fireworks")

    def brightness(self, now: float) -> int:
        """Helligkeit fürs Panel nach Uhrzeit (Config.brightness); fürs Feuerwerk um
        Mitternacht an Neujahr auch in der Ruhezeit, dann so hell wie abends."""
        b = self.cfg.brightness(now)
        return self.cfg.brightness_evening if b == 0 and self.new_year(now) else b

    def frame_bytes(self, img: Image.Image, brightness: int) -> bytes:
        """Für den ESP32: [Version, Helligkeit, Breite, Höhe] + RGB, zeilenweise. Bei Helligkeit 0 schwarz: Ein
        Panel lässt das Bild sonst schwach rot durchscheinen."""
        W, H = img.size
        rgb = img.tobytes() if brightness > 0 else bytes(W * H * 3)
        return bytes([PROTO_VERSION, max(0, min(255, brightness)), W, H]) + rgb

    def png(self, img: Image.Image, scale: int = 6, gap: bool = True) -> bytes:
        """Vergrößerte Vorschau. gap=True zeichnet jede LED als Quadrat mit
        dunklem Rand, das kommt dem echten Panel näher."""
        W, H = img.size
        big = img.resize((W * scale, H * scale), Image.NEAREST)
        if gap and scale >= 3:
            grid = self._grid_cache.get(scale)
            if grid is None:
                tile = Image.new("L", (scale, scale), 255)
                px = tile.load()
                for i in range(scale):
                    px[i, 0] = px[0, i] = px[i, scale - 1] = px[scale - 1, i] = 0
                grid = Image.new("L", (W * scale, H * scale))
                for y in range(0, H * scale, scale):
                    for x in range(0, W * scale, scale):
                        grid.paste(tile, (x, y))
                self._grid_cache[scale] = grid
            dark = Image.new("RGB", big.size, (14, 14, 14))
            big = Image.composite(big, dark, grid)
        buf = io.BytesIO()
        big.save(buf, format="PNG")
        return buf.getvalue()

    # ------------------------------------------------------------ Auswahl --
    def _pick(self, model: DisplayModel, now: float) -> tuple[Flight, int]:
        """Welcher Flug und welche Infoseite gerade dran ist: Jeder Flug zeigt jede
        Infoseite einmal (die Landezeit nur, wenn einer landet), mindestens aber
        FLIGHT_SECONDS lang, dann kommt der nächste in der Reihenfolge der
        Himmelspunkte. Ändert sich die Liste (der vordere landet), behält der gezeigte
        trotzdem seine volle Zeit; ist er selbst weg, kommt gleich sein Nachfolger."""
        which = self.cfg.info_pages
        landing = any(fl.land_eta_s is not None for fl in model.flights)
        n_pages = max(1, len(which) - ("eta" in which and not landing))
        ps = self.cfg.page_seconds
        per_flight = max(n_pages * ps, self.cfg.flight_seconds)
        flights = sorted(model.flights, key=self._reading_order)
        keys = [fl.icao24 for fl in flights]
        rot = self.rotation
        if rot.shown in keys:
            i = keys.index(rot.shown)
            if now >= rot.since + per_flight:                       # Zeit um: der nächste
                i, rot.since = (i + 1) % len(keys), now
        else:                                                       # neu, oder er ist weg
            later = rot.order[rot.order.index(rot.shown) + 1:] if rot.shown in rot.order else []
            i, rot.since = next((keys.index(k) for k in later if k in keys), 0), now
        rot.shown, rot.order = keys[i], keys
        return flights[i], int(max(0.0, now - rot.since) // ps) % n_pages

    def _reading_order(self, f: Flight) -> tuple:
        """Reihenfolge der Himmelspunkte und des Wechsels, siehe _sky_dots."""
        return f.seq is None, f.seq or 0, (f.bearing - self.cfg.view_from) % 360

    def _sky_dots(self, model: DisplayModel, fl: Flight) -> list[tuple[tuple[int, int, int], bool]]:
        """(Statusfarbe, ist der gezeigte Flug) für jeden Flug im Wechsel, der im
        Sichtfeld ist. Gelesen wird von links nach rechts: links der, der zuerst
        landet, dann die Landefolge; Starts und Überflüge danach, nach Richtung im
        Sichtfeld. (Vom Fenster aus gesehen landet oft der rechteste zuerst; nach
        dieser Geometrie zu sortieren war nicht intuitiv.) Nur Flüge, die das Panel
        auch zeigt: Jeder Punkt leuchtet irgendwann. Leer bei weniger als zwei oder
        wenn der gezeigte Flug nicht im Sichtfeld ist. Seltene (Flight.rare) in Gold."""
        seen = sorted((f for f in model.flights if f.visible), key=self._reading_order)
        idx = next((i for i, f in enumerate(seen) if f is fl), None)
        if len(seen) < 2 or idx is None:
            return []
        lo = max(0, min(idx - MAX_DOTS // 2, len(seen) - MAX_DOTS))   # Fenster um den gezeigten
        return [(GOLD if f.rare else STATUS_COLORS[f.status], f is fl) for f in seen[lo:lo + MAX_DOTS]]

    @staticmethod
    def _draw_dots(img: Image.Image, x: int, y: int, dots, f: float) -> None:
        for i, (col, lit) in enumerate(dots):
            c = dim(col, f if lit else f * (RARE_DOT_DIM if col == GOLD else DOT_DIM))
            img.paste(c, (x + i * DOT_PITCH, y, x + i * DOT_PITCH + DOT, y + DOT))

    @staticmethod
    def _dots_width(dots) -> int:
        return len(dots) * DOT_PITCH - (DOT_PITCH - DOT) if dots else 0

    # ------------------------------------------------------------ Layouts --
    def _second_line(self, fl: Flight, avail: int) -> str:
        """Zeile 2: die Strecke mit Städten, wenn sie in der großen Schrift passt (auch neben dem Typcode), sonst mit
        Codes: Kleine Schrift liest vom Sofa aus keiner. Ohne Strecke, was der Flug ist (aircraft.second_line)."""
        local = self.cfg.local_airport_iata
        if self.cfg.city_names:
            route = route_with_cities(fl.origin, fl.dest, local, self.cities)
            code = type_code_width(fl, self.cfg.info_pages)     # der Typ soll neben der Strecke stehen bleiben
            if route and FONT_MID.text_width(route) + code <= avail:
                return route
        return second_line(fl.origin, fl.dest, fl.status, fl.label, local)

    def _layout_c(self, img: Image.Image, fl: Flight, page: int, logo: Image.Image | None, f: float,
                  dots=()) -> None:
        """logo None: ein graues Symbol, Flugzeug bei Airlines, sonst Kleinflugzeug oder Hubschrauber."""
        side = LOGO_WITH_DOTS if dots else LOGO_COL     # mit Himmelspunkten darunter kleiner
        if logo is None:
            logo = type_icon(fl, side)
        if f < 1.0:
            logo = Image.eval(logo, lambda v: int(v * f))
        if logo.size != (side, side):
            logo = logo.resize((side, side), Image.LANCZOS)
        img.paste(logo, ((LOGO_COL - side) // 2, 0))
        if dots:
            self._draw_dots(img, (LOGO_COL - self._dots_width(dots)) // 2, img.height - DOT, dots, f)
        x0 = LOGO_COL + 2               # Text beginnt immer gleich weit rechts
        avail = img.width - x0

        # Zeile 1: Pfeil + Airline (oder Callsign, wenn kein Name bekannt)
        name = fl.airline or fl.callsign
        headline(img, x0, ROW1, f"{status_glyph(fl.status)} {name}", NAME, f, avail, lead=STATUS_COLORS[fl.status])

        # Zeile 2: Route, sonst was der Flug ist, sonst ?→BER; rechtsbündig der Typ
        route = self._second_line(fl, avail)
        tw = type_width(fl, route, avail, self.cfg.info_pages)
        line(img, x0, ROW2, route, INFO, f, avail - tw)
        if tw:
            right(img, FONT_MID, ROW2, fl.actype, MUTED, f)

        # Zeile 3: wechselnde Info, ohne das Rufzeichen, wenn es oben schon steht
        pages = info_pages(fl, shown_elsewhere(fl.callsign, name, route), self.cfg.info_pages)
        line(img, x0, ROW3, pages[page % len(pages)], INFO, f, avail)

    def _layout_a(self, img: Image.Image, fl: Flight, page: int, f: float, dots=()) -> None:
        W = img.width
        # Zeile 1: Pfeil + Name links, Rufzeichen rechts, wenn beides passt und der Name
        # es nicht schon ist. Sonst geht der Name vor (Christoph 31 statt "Christop CHX31"),
        # und das Rufzeichen kommt unten in den Wechsel.
        name = fl.airline or ""
        glyph = status_glyph(fl.status)
        head = f"{glyph} {name}".rstrip() if name else glyph
        cs = "" if shown_elsewhere(fl.callsign, name) else fl.callsign
        if cs and name and FONT_BIG.text_width(head) + 6 + FONT_BIG.text_width(cs) > W:
            cs = ""
        csw = FONT_BIG.text_width(cs) if cs else 0
        col = STATUS_COLORS[fl.status]
        headline(img, 0, ROW1, head, NAME, f, W - (csw + 6 if cs else 0), lead=col)
        if cs:
            right(img, FONT_BIG, ROW1, cs, NAME, f)

        # Zeile 2: Route, sonst was der Flug ist, sonst ?→BER; Typ rechts
        route = self._second_line(fl, W)
        tw = type_width(fl, route, W, self.cfg.info_pages)
        line(img, 0, ROW2, route, INFO, f, W - tw)
        if tw:
            right(img, FONT_MID, ROW2, fl.actype, MUTED, f)

        # Zeile 3: wechselnde Info, rechts die Himmelspunkte, wenn Platz ist; ohne
        # Rufzeichen, wenn es schon oben steht
        pages = info_pages(fl, bool(cs) or shown_elsewhere(fl.callsign, name, route), self.cfg.info_pages)
        dw = self._dots_width(dots)
        line(img, 0, ROW3, pages[page % len(pages)], INFO, f, W - (dw + 6 if dots else 0))
        if dots:
            self._draw_dots(img, W - dw, img.height - DOT, dots, f)

    def _layout_b(self, img: Image.Image, model: DisplayModel, now: float, f: float) -> None:
        W = img.width
        for i, y in enumerate((3, 19)):
            if i >= len(model.flights):
                if i == 1:
                    txt = datetime.fromtimestamp(now).strftime("%H:%M")
                    FONT_SMALL.draw(img, W - FONT_SMALL.text_width(txt), y, txt, dim(CLOCK, f))
                continue
            fl = model.flights[i]
            col = dim(STATUS_COLORS[fl.status], f)
            name = fl.airline or fl.callsign
            x = FONT_SMALL.draw(img, 0, y, f"{status_glyph(fl.status)} ", col)
            x = FONT_SMALL.draw(img, x, y, FONT_SMALL.fit(name, 60), dim(NAME, f))
            info = f"{fl.other_airport[:3]} {alt_text(fl)}".strip()
            if fl.actype and FONT_SMALL.text_width(info + " " + fl.actype) <= W - x - 6:
                info = f"{info} {fl.actype}"
            while info and FONT_SMALL.text_width(info) > W - x - 4:
                info = info[:-1]
            FONT_SMALL.draw(img, W - FONT_SMALL.text_width(info), y, info, dim(INFO, f))

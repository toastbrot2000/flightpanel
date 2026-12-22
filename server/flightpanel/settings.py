"""Einstellungsseite eines Panels (SETTINGS_PAGE=1), fürs Telefon gemacht. Geladen wird das Modul nur mit dem
Schalter (web.make_web_app, web.make_public_app).

Zuerst die Einrichtung (render_setup, setup.js): Standort, Blickrichtung, Themen, ein Schritt je Bildschirm. Sie kommt
von selbst, solange Standort oder Sichtfeld fehlt (config.needs_setup), und jederzeit mit ?setup=1; ?all=1 überspringt
sie. Danach die Einstellungen (render): offen steht nur, was man öfter braucht (Fenster, Themen, Helligkeit und
Ruhezeit), alles andere unter "Erweitert".

  GET  /settings   die Einrichtung oder das Formular, gebaut aus den Panel-Feldern in config.py (Gruppe, Erklärung,
                   Default): Was hier keinen Platz hat (WINDOW, CALIB, LIGHT), steht von selbst unter "Erweitert".
                   Was gespeichert ist, steht im Feld, der Default als Platzhalter; jeder Wert geht durch html.escape.
  POST /settings   {"settings": {NAME: "Wert" | null}} als JSON; null oder leer setzt zurück. Geprüft genau wie
                   panels set (panels.check, panels.check_card), dann in die Datenbank, und main.App baut das Panel
                   sofort neu (_sync_panels). Ein Fehler gibt 400 mit {"error": Satz, "key": NAME oder null}; die
                   Datenbank bleibt, wie sie war.

Schreiben nur als application/json (sonst 415), mit höchstens MAX_BODY Byte (sonst 413) und einem Origin, den die
Handler zulassen (sonst 403): am LAN-Port eine Seite dieses Servers (web.same_origin, web.lan_origin), am Zugang von
außen genau https://<PUBLIC_HOST> (web.make_public_app). Welches Panel gemeint ist, sagt der Resolver der Handler:
am LAN-Port das Panel am LAN-Port, von außen das der Anmeldung.

Skripte und Stil liegen in static/ (settings.js, setup.js, location.js,
settings.css), nicht in der Seite: Die Content-Security-Policy
(web.SECURITY_HEADERS) lässt nur Dateien vom Server selbst laufen. Zum Eichen holt die Seite alle 5 s display.json
und baut die Liste der Flugzeuge nur mit textContent: Callsigns und Typen kommen aus ADS-B, also von Fremden."""

import html
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import Field

from aiohttp import web

from .cards import ABOUT, CARDS, GROUPS
from .config import (
    CARD_PREFIX,
    INFO_PAGES,
    LAYOUT_NAMES,
    LAYOUTS,
    _hours,
    _pages,
    card_off,
    default_text,
    is_owner_key,
    is_panel_key,
    needs_setup,
    panel_fields,
    parse_layout,
)
from .panels import check, check_card
from .web import Handlers, add, add_static, page_top, read_static

log = logging.getLogger("settings")

MAX_BODY = 16 * 1024
STATIC = read_static("settings.css", "settings.js", "setup.js", "location.js")
# Was die Seite als Feld zeigt: daneben kann ein Fehler stehen
FIELDS = (frozenset(f.metadata["env"] for f in panel_fields())
          | frozenset(f"{CARD_PREFIX}{c.id.upper()}" for c in CARDS))
# Wo ein Feld steht; alle übrigen kommen nach ihrer Gruppe unter "Erweitert"
CALIB = ("VIEW_FROM", "VIEW_TO", "VIEW_MIN_ELEV")
WINDOW = ("VIEW_ONLY",)
LIGHT = ("BRIGHTNESS_DAY", "BRIGHTNESS_EVENING", "QUIET_HOURS")
# Themen: ein Schalter für alle Karten dieser Gruppen (cards.GROUPS). Uhr und Notfall gibt es nur einzeln.
THEMES = (
    ("flughafen", "Flughafen", "Starts, Landungen, Radar und das Wetter am Platz.", ("nützlich",)),
    ("himmel", "Satelliten und Sonne", "Raumstationen, Starlink-Ketten, helle Satelliten, Auf- und Untergang.",
     ("himmel",)),
    ("statistik", "Statistik", "Tageszahlen, Sammelalbum und seltene Flugzeuge.", ("nerdig",)),
    ("extras", "Feiertage und Spielereien", "Weihnachten, Neujahr und eine Taube.", ("saison", "spaß")),
)
INFO_NAMES = {"eta": "Landezeit", "alt": "Höhe", "dist": "Entfernung", "callsign": "Flugnummer"}

PAGE = """<main class="page form-page">
<header class="head">
<h1>Einstellungen</h1>
<noscript><p class="error">Speichern und Eichen brauchen JavaScript.</p></noscript>
</header>
<form id="settings" class="settings" action="/settings" method="post" novalidate>
<section class="block" aria-labelledby="t-window">
<h2 id="t-window">Dein Fenster</h2>
<div class="compass-wrap"><canvas id="compass" class="compass" width="320" height="320" role="img"
 aria-label="Sichtfeld und Flugzeuge von oben, Norden oben"></canvas></div>
<p class="view-text" id="view-text"></p>
<a class="ghost wide" href="/settings?setup=1">Standort und Blickrichtung ändern</a>
{window}<details class="more" id="calib-more">
<summary>Mit einem Flugzeug genau einstellen</summary>
<div class="more-body">
{calib}</div>
</details>
</section>
<section class="block" aria-labelledby="t-content">
<h2 id="t-content">Was das Panel zeigt</h2>
<p class="hint">Flüge kommen immer zuerst. Das hier läuft, wenn gerade keiner zu sehen ist.</p>
{themes}<details class="more" id="cards-more">
<summary>Einzeln auswählen</summary>
<div class="more-body">
{cards}</div>
</details>
</section>
<section class="block" aria-labelledby="t-light">
<h2 id="t-light">Helligkeit</h2>
{light}</section>
<details class="more advanced" id="advanced">
<summary>Erweitert</summary>
<div class="more-body">
<p class="hint">Ein leeres Feld hat den Standardwert, der grau darin steht.</p>
{advanced}</div>
</details>
<div class="bar">
<p id="status" class="status" role="status">Alles gespeichert.</p>
<button type="submit" class="save">Speichern</button>
</div>
</form>
</main>
</body>
</html>
"""

SETUP = """<main class="page setup-page">
<noscript><p class="error">Die Einrichtung braucht JavaScript. <a href="/settings?all=1">Zu allen
Einstellungen</a></p></noscript>
<form id="setup" class="setup" action="/settings" method="post" novalidate>
<p class="progress" id="progress" role="status">Schritt 1 von 3</p>
<section class="step" data-step="1" aria-labelledby="s1">
<h1 id="s1" tabindex="-1">Wo steht das Panel?</h1>
<p class="lead">Damit es weiß, welche Flugzeuge und Satelliten bei dir vorbeikommen.</p>
<button type="button" class="save wide" id="locate" hidden>Hier bin ich</button>
<div class="field paste">
<label class="label" for="paste">Koordinaten einfügen</label>
<input type="text" id="paste" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="52.52, 13.40"
 aria-describedby="paste-note">
<p class="hint" id="paste-note">{place}</p>
</div>
</section>
<section class="step" data-step="2" aria-labelledby="s2" hidden>
<h1 id="s2" tabindex="-1">Wohin schaut das Fenster?</h1>
<p class="lead">Tippe die Richtung an, in die du hinausschaust. {view}</p>
<div class="dial" role="radiogroup" aria-labelledby="s2">
{dial}</div>
<button type="button" class="ghost wide" id="heading" hidden>Mit dem Handy messen</button>
<p class="hint" id="heading-note" role="status"></p>
</section>
<section class="step" data-step="3" aria-labelledby="s3" hidden>
<h1 id="s3" tabindex="-1">Was möchtest du sehen?</h1>
<p class="lead">Flüge kommen immer zuerst. Das hier läuft, wenn gerade keiner zu sehen ist.</p>
{themes}</section>
<section class="step" data-step="4" aria-labelledby="s4" hidden>
<h1 id="s4" tabindex="-1">Fertig</h1>
<p class="lead">Dein Panel zeigt es in ein paar Sekunden.</p>
<div class="device"><img id="result" class="screen" alt="Was das Panel gerade zeigt" width="768" height="192"></div>
<div class="done-links"><a class="save wide" href="/">Zur Live-Ansicht</a>
<a class="ghost wide" href="/settings">Weitere Einstellungen</a></div>
</section>
<p class="error" id="setup-error" role="alert" hidden></p>
<div class="bar" id="setup-bar">
<a class="skip" id="skip" href="/settings?all=1">Überspringen</a>
<button type="button" class="ghost" id="back" hidden>Zurück</button>
<button type="submit" class="save" id="next">Weiter</button>
</div>
</form>
</main>
</body>
</html>
"""
# Die Richtungen im Kreis, Zeile für Zeile, in der Mitte rundum
DIAL = (("NW", 315, "Nordwesten"), ("N", 0, "Norden"), ("NO", 45, "Nordosten"),
        ("W", 270, "Westen"), ("Rundum", "all", "Rundum, etwa im Garten"), ("O", 90, "Osten"),
        ("SW", 225, "Südwesten"), ("S", 180, "Süden"), ("SO", 135, "Südosten"))

CALIBRATION = """<section class="calib" id="calib" aria-label="Flugzeuge in der Nähe">
<p class="hint">Warte, bis ein Flugzeug genau am Rand deines Fensters zu sehen ist, und tippe bei ihm auf Links oder
Rechts. Höhe übernimmst du, wenn es knapp über Dächern oder Bäumen steht.</p>
<ol class="planes" id="planes"></ol>
<p class="hint" id="planes-note">Lade Flugzeuge …</p>
<p class="calib-note" id="calib-note" role="status"></p>
</section>
"""


class Refused(ValueError):
    """Was nicht gespeichert wird: der Satz für die Seite und, wenn sie es als Feld zeigt, der Name dazu."""

    def __init__(self, message: str, key: str | None = None):
        super().__init__(message)
        self.key = key


class SettingsPage:
    """Die Seite für das Panel, das die Handler h auflösen, mit ihrer Origin-Regel."""

    def __init__(self, h: Handlers):
        self.h = h

    def add_routes(self, web_app: web.Application, kind: str | None = None) -> None:
        """Seite, Speichern, Skript und Stil; am Zugang von außen mit der Identitätsklasse kind (email)."""
        add(web_app, "GET", "/settings", self.get, kind)
        add(web_app, "POST", "/settings", self.post, kind)
        add_static(web_app, STATIC, kind)

    async def get(self, req: web.Request) -> web.Response:
        p = self.h.panel(req)
        row = self.h.app.db.panel_get(p.id)
        stored = row["settings"] if row else {}
        setup = "setup" in req.query or (needs_setup(stored) and "all" not in req.query)
        return web.Response(text=render_setup(stored) if setup else render(stored), content_type="text/html",
                            headers={"Cache-Control": "no-store"})

    async def post(self, req: web.Request) -> web.Response:
        origin = req.headers.get("Origin")
        if not origin or not self.h.origin_ok(origin, req):
            return _refuse(403, "Gespeichert wird nur von dieser Seite aus: Der Browser schickte einen fremden oder "
                                "keinen Origin.")
        if req.content_type != "application/json":
            return _refuse(415, "Erwartet JSON (Content-Type: application/json).")
        body = await _read(req)
        if body is None:
            return _refuse(413, f"Zu viele Daten, höchstens {MAX_BODY // 1024} KB.")
        app, p = self.h.app, self.h.panel(req)
        try:
            changes = _changes(body)
            row = app.db.panel_get(p.id)
            if row is None:
                raise Refused("Dieses Panel steht nicht mehr in der Datenbank.")
            new = merge(row["settings"], changes)
            try:
                check(app.server_cfg, p.id, new)
            except ValueError as e:
                raise Refused(str(e), _named(str(e))) from None
        except Refused as e:
            return _refuse(400, str(e), e.key)
        app.db.panel_set_settings(p.id, new)
        changed = sorted(k for k in new.keys() | row["settings"].keys() if new.get(k) != row["settings"].get(k))
        log.info("Panel %s: auf der Einstellungsseite gespeichert: %s", p.id, ", ".join(changed) or "nichts geändert")
        try:
            app._sync_panels()              # sofort übernehmen, nicht erst beim nächsten Abruf
        except Exception as e:              # etwa Datenbank gesperrt: gespeichert ist es, die Abrufschleife zieht nach
            log.warning("Panel %s: gespeichert, aber noch nicht übernommen: %s", p.id, e)
        return web.json_response({"ok": True})


def merge(stored: Mapping[str, str], changes: Mapping[str, str | None]) -> dict[str, str]:
    """Wie panels set: Ein Name ersetzt, was unter ihm gespeichert ist, in jeder Schreibweise (von Hand klein
    geschrieben); null oder leer setzt ihn zurück. Was nicht in changes steht, bleibt, wie es ist."""
    new = {k: v for k, v in stored.items() if k.strip().upper() not in changes}
    new.update({k: v.strip() for k, v in changes.items() if v is not None and v.strip()})
    return new


def _changes(body: bytes) -> dict[str, str | None]:
    """{"settings": {NAME: "Wert" | null}} -> {NAME: Wert oder None}. Nur Panel-Einstellungen, groß geschrieben wie
    in panels keys, und nur Karten, die es gibt; sonst Refused, und nichts wird gespeichert."""
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError):        # kein JSON, kein UTF-8, oder tausendfach verschachtelt
        raise Refused("Kein lesbares JSON.") from None
    if not isinstance(doc, dict) or doc.keys() != {"settings"} or not isinstance(doc["settings"], dict):
        raise Refused('Erwartet {"settings": {NAME: "Wert" oder null}}.')
    out: dict[str, str | None] = {}
    for key, value in doc["settings"].items():
        if key != key.strip().upper() or not is_panel_key(key):
            raise Refused(f"{key}: keine Panel-Einstellung")
        if is_owner_key(key):
            raise Refused(f"{key}: stellt nur der Betreiber ein, mit panels set", _shown(key))
        try:
            check_card(key)
        except ValueError as e:
            raise Refused(str(e)) from None
        if value is not None and not isinstance(value, str):
            raise Refused(f"{key}: Der Wert gehört als Text in Anführungszeichen, oder null", _shown(key))
        out[key] = value
    return out


_NAMED = re.compile(r"([A-Z][A-Z0-9_]*)[=/]")     # "HOME_LAT='95': …", "HOME_LAT/HOME_LON liegen …"


def _named(message: str) -> str | None:
    """Das Feld, das ein Fehler der Parser oder von panels.check nennt (er beginnt mit dem Namen), wenn die Seite es
    zeigt."""
    m = _NAMED.match(message)
    return _shown(m[1]) if m else None


def _shown(key: str) -> str | None:
    return key if key in FIELDS else None


async def _read(req: web.Request) -> bytes | None:
    """Der Inhalt der Anfrage, höchstens MAX_BODY Byte; None, wenn es mehr sind, auch ohne Content-Length."""
    if (req.content_length or 0) > MAX_BODY:
        return None
    body = bytearray()
    async for chunk in req.content.iter_chunked(4096):
        body += chunk
        if len(body) > MAX_BODY:
            return None
    return bytes(body)


def _refuse(status: int, message: str, key: str | None = None) -> web.Response:
    return web.json_response({"error": message, "key": key}, status=status)


# ------------------------------------------------------------------------------------------------- Seite --
STYLE = '<link rel="stylesheet" href="/static/settings.css">\n'
SCRIPTS = STYLE + '<script src="/static/settings.js" defer></script>\n'
SETUP_SCRIPTS = (STYLE + '<script src="/static/location.js" defer></script>\n'
                 '<script src="/static/setup.js" defer></script>\n')


def render(settings: Mapping[str, object]) -> str:
    """Die Einstellungen zu den gespeicherten Werten eines Panels (roh, wie sie in der Datenbank stehen)."""
    rows = {f.metadata["env"]: _field(f, settings) for f in panel_fields()}

    def take(keys: tuple[str, ...]) -> str:
        return "".join(rows.pop(k) for k in keys)

    window, calib, light = take(WINDOW), take(CALIB) + CALIBRATION, take(LIGHT)
    groups: dict[str, list[str]] = {}
    for f in panel_fields():
        if f.metadata["env"] in rows:
            groups.setdefault(f.metadata["panel"][0], []).append(rows[f.metadata["env"]])
    advanced = "".join(f'<section class="group"><h3>{html.escape(name)}</h3>\n{"".join(g)}</section>\n'
                       for name, g in groups.items())
    return (page_top("flightpanel · Einstellungen", "/settings", True, SCRIPTS)
            + PAGE.format(window=window, calib=calib, themes=_themes(settings), cards=_cards(settings), light=light,
                          advanced=advanced))


def render_setup(settings: Mapping[str, object]) -> str:
    """Die Einrichtung in drei Schritten. Was schon gespeichert ist, bleibt, bis man es hier ändert; Koordinaten
    stehen nicht auf der Seite."""
    have = {k.strip().upper() for k, v in settings.items() if _raw(v)}
    dial = "".join(
        f'<label class="wind{" all" if value == "all" else ""}"><input type="radio" name="dir" value="{value}" '
        f'aria-label="{name}"><span>{short}</span></label>\n' for short, value, name in DIAL)
    place = ("Ein Standort ist schon eingetragen. Stimmt er, geh einfach weiter."
             if {"HOME_LAT", "HOME_LON"} <= have else
             "In Google Maps oder Apple Karten lange auf dein Haus tippen und die Koordinaten kopieren.")
    view = "Eine Richtung ist schon eingestellt. Stimmt sie, geh einfach weiter." if "VIEW_FROM" in have else ""
    page = SETUP.format(place=place, view=view, dial=dial, themes=_themes(settings))
    page = page.replace('id="setup" class', f'id="setup" data-place="{int({"HOME_LAT", "HOME_LON"} <= have)}" '
                        f'data-view="{int("VIEW_FROM" in have)}" class', 1)
    return page_top("flightpanel · Einrichten", "/settings", True, SETUP_SCRIPTS) + page


def _themes(settings: Mapping[str, object]) -> str:
    """Ein Schalter je Thema: an, sobald eine seiner Karten an ist. data-cards nennt sie; gespeichert werden immer
    die Karten (CARD_<ID>), nie das Thema."""
    out = []
    for tid, title, about, groups in THEMES:
        keys = [f"{CARD_PREFIX}{c.id.upper()}" for c in CARDS if c.group in groups]
        on = any(not card_off(settings.get(k)) for k in keys)
        out.append(f'<div class="field switch-field theme"><label class="switch"><span class="switch-text">'
                   f'<span class="label" id="theme-{tid}">{html.escape(title)}</span>'
                   f'<span class="hint" id="about-{tid}">{html.escape(about)}</span></span>'
                   f'<input type="checkbox" role="switch" data-cards="{" ".join(keys)}" '
                   f'aria-labelledby="theme-{tid}" aria-describedby="about-{tid}"{" checked" if on else ""}>'
                   f'</label></div>\n')
    return "".join(out)


def _field(f: Field, settings: Mapping[str, object]) -> str:
    """Ein Feld mit Name, Satz dazu und dem passenden Bedienelement. Leer heißt Standard: Textfelder zeigen ihn als
    Platzhalter; Schalter, Regler, Uhrzeiten, Infoseiten und Aufteilung zeigen ihn als Wert und tragen ihn in
    data-default, und settings.js schickt null, solange er gilt. Kommazahlen mit Punkt, darum die normale Tastatur
    und nicht die für Zahlen (auf einem deutschen iPhone hat sie nur ein Komma)."""
    key = f.metadata["env"]
    ui = f.metadata["ui"]
    raw = _raw(settings.get(key))
    parse = f.metadata["parse"]
    esc = html.escape
    default = esc(default_text(f))
    hint = f'<p class="hint" id="hint-{key}">{esc(ui.hint)}</p>\n' if ui.hint else ""
    described = f"err-{key}" + (f" hint-{key}" if ui.hint else "")
    error = f'<p class="error" id="err-{key}" hidden></p>\n'
    hidden = f'<input type="hidden" id="f-{key}" data-key="{key}" data-default="{default}" value="{esc(raw)}">\n'
    head = f'<div class="field" id="row-{key}">\n'
    group_label = f'<p class="label" id="label-{key}">{esc(ui.label)}</p>\n{hint}'
    if f.metadata.get("owner"):                     # nur zu sehen: settings.js lässt gesperrte Felder weg
        return (f'{head}<label class="label" for="f-{key}">{esc(ui.label)}</label>\n{hint}'
                f'<div class="input"><input type="text" id="f-{key}" data-key="{key}" value="{esc(raw)}" '
                f'placeholder="{default or "wie der Server"}" disabled aria-describedby="{described} owner-{key}">'
                f'</div>\n'
                f'<p class="hint" id="owner-{key}">Stellt der Betreiber ein (panels set).</p>\n{error}</div>\n')
    if isinstance(f.default, bool):
        on = parse(raw) if raw else f.default
        return (f'<div class="field switch-field" id="row-{key}">\n<label class="switch">'
                f'<span class="switch-text"><span class="label" id="label-{key}">{esc(ui.label)}</span>'
                f'{_span_hint(ui.hint, key)}</span><input type="checkbox" role="switch" '
                f'data-default="{"1" if f.default else "0"}" id="f-{key}" data-key="{key}" '
                f'aria-labelledby="label-{key}" aria-describedby="{described}"{" checked" if on else ""}>'
                f'</label>\n{error}</div>\n')
    if parse is parse_layout:
        current = _layout(raw) or f.default
        options = "".join(
            f'<label class="layout-option"><input type="radio" name="layout-pick" value="{x}"'
            f'{" checked" if x == current else ""}><img src="/frame.png?layout={x}&amp;sample=1&amp;scale=3&amp;gap=0" '
            f'alt="" width="384" height="96" loading="lazy"><span>{esc(LAYOUT_NAMES[x])}</span></label>'
            for x in LAYOUTS)
        return (f'{head}{group_label}<div class="layouts" role="radiogroup" aria-labelledby="label-{key}" '
                f'data-for="{key}">{options}</div>\n{hidden}{error}</div>\n')
    if parse is _pages:
        chosen = [p for p in _parts(raw or default_text(f)) if p in INFO_PAGES]
        order = chosen + [p for p in INFO_PAGES if p not in chosen]
        boxes = "".join(f'<label class="check-chip"><input type="checkbox" value="{p}"'
                        f'{" checked" if p in chosen else ""}><span>{esc(INFO_NAMES.get(p, p))}</span></label>'
                        for p in order)
        return (f'{head}{group_label}<div class="check-chips" role="group" aria-labelledby="label-{key}" '
                f'data-for="{key}">{boxes}</div>\n{hidden}{error}</div>\n')
    if parse is _hours:
        start, end = [*_parts(raw or default_text(f), "-"), "", ""][:2]
        off = ui.can_off and bool(start) and _hhmm(start) == _hhmm(end)
        if off:                                         # zum Wiedereinschalten stehen die Standardzeiten da
            start, end = [*_parts(default_text(f), "-"), "", ""][:2]
        times = "".join(
            f'<label class="time"><span>{word}</span><input type="time" value="{esc(_hhmm(t))}" '
            f'aria-label="{esc(ui.label)} {word}"></label>' for word, t in (("von", start), ("bis", end)))
        if ui.can_off:                                  # Schalter statt zweimal derselben Uhrzeit
            group_label = (f'<label class="switch"><span class="switch-text"><span class="label" id="label-{key}">'
                           f'{esc(ui.label)}</span>{_span_hint(ui.hint, key)}</span><input type="checkbox" '
                           f'role="switch" class="times-on" data-for="{key}" aria-labelledby="label-{key}" '
                     f'aria-describedby="err-{key}{f" hint-{key}" if ui.hint else ""}"'
                           f'{"" if off else " checked"}></label>\n')
        return (f'{head}{group_label}<div class="times" role="group" aria-labelledby="label-{key}" '
                f'data-for="{key}"{" hidden" if off else ""}>{times}</div>\n{hidden}{error}</div>\n')
    if ui.slider:
        lo, hi, step = ui.slider
        return (f'{head}<div class="label-row"><label class="label" for="f-{key}">{esc(ui.label)}</label>'
                f'<output class="level" for="f-{key}" id="out-{key}"></output></div>\n{hint}'
                f'<input type="range" id="f-{key}" data-key="{key}" data-default="{default}" min="{lo:g}" '
                f'max="{hi:g}" step="{step:g}" value="{esc(raw or default_text(f))}" aria-describedby="{described}">\n'
                f'{error}</div>\n')
    digits = ' inputmode="numeric"' if type(f.default) is int else ""      # nur ganze Zahlen ab 0
    unit = f'<span class="unit" aria-hidden="true">{esc(ui.unit)}</span>' if ui.unit else ""
    return (f'{head}<label class="label" for="f-{key}">{esc(ui.label)}</label>\n{hint}'
            f'<div class="input{" has-unit" if ui.unit else ""}"><input type="text" id="f-{key}" name="{key}" '
            f'data-key="{key}" value="{esc(raw)}" placeholder="{esc(_placeholder(f))}" autocomplete="off" '
            f'autocapitalize="off" spellcheck="false"{digits} aria-describedby="{described}">{unit}</div>\n'
            f'{error}</div>\n')


def _placeholder(f: Field) -> str:
    """Der Standard im leeren Feld, Kommazahlen ohne ".0" (6000 statt 6000.0)."""
    return f"{f.default:g}" if type(f.default) is float else default_text(f)


def _span_hint(hint: str, key: str) -> str:
    return f'<span class="hint" id="hint-{key}">{html.escape(hint)}</span>' if hint else ""


def _parts(raw: str, sep: str = ",") -> list[str]:
    return [p.strip().lower() for p in raw.split(sep) if p.strip()]


def _hhmm(text: str) -> str:
    """"6:30" -> "06:30", wie ein Zeitfeld es braucht; Unlesbares bleibt leer."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    return f"{int(m[1]):02d}:{m[2]}" if m and int(m[1]) < 24 and int(m[2]) < 60 else ""


def _layout(raw: str) -> str:
    """Das gespeicherte LAYOUT; Unsinn von früher zeigt den Standard (Speichern räumt ihn weg)."""
    try:
        return parse_layout(raw) if raw else ""
    except ValueError:
        return ""


def _cards(settings: Mapping[str, object]) -> str:
    """Ein Schalter je Karte, nach Gruppen: an ist der Standard (gespeichert wird dann nichts), aus speichert
    CARD_<ID>=0."""
    by_group: dict[str, list[str]] = {}
    for c in CARDS:
        key = f"{CARD_PREFIX}{c.id.upper()}"
        title, about = ABOUT.get(c.id, (c.id, ""))
        checked = "" if card_off(settings.get(key)) else " checked"
        by_group.setdefault(c.group, []).append(
            f'<div class="field switch-field" id="row-{key}"><label class="switch">'
            f'<span class="switch-text"><span class="label" id="label-{key}">{html.escape(title)}</span>'
            f'<span class="hint" id="hint-{key}">{html.escape(about)}</span></span>'
            f'<input type="checkbox" role="switch" aria-labelledby="label-{key}" aria-describedby="hint-{key}" '
            f'data-default="1" id="f-{key}" data-key="{key}"{checked}>'
            f'</label><p class="error" hidden></p></div>\n')
    return "".join(f'<h3 class="card-group">{html.escape(GROUPS.get(g, g))}</h3>\n<div class="cards">\n'
                   f'{"".join(rows)}</div>\n' for g, rows in by_group.items())


def _raw(v) -> str:
    """Ein gespeicherter Wert als Text (eine Zahl aus einer Handänderung wie ihr Text)."""
    return "" if v is None else str(v).strip()

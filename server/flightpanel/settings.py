"""Die Seite eines Panels mit SETTINGS_PAGE=1, fürs Telefon gemacht: oben, was es gerade zeigt, darunter die Flüge in
der Nähe und alle Einstellungen. Geladen wird das Modul nur mit dem Schalter (web.make_web_app, web.make_public_app).

Zuerst die Einrichtung (render_setup, setup.js): Standort, Blickrichtung, Themen, ein Schritt je Bildschirm. Sie kommt
unter /settings von selbst, solange Standort oder Sichtfeld fehlt (config.needs_setup), und jederzeit mit ?setup=1;
?all=1 überspringt sie.

Danach die eine Seite unter / (render, settings.js), mit fünf Abschnitten zum Aufklappen. Zugeklappt sagt jeder, wie er
steht. Es gibt keinen Knopf zum Speichern: Jede Änderung geht sofort an den Server und lässt sich zurücknehmen. Was
man selten braucht, steht unter "Erweitert", gebaut aus den Panel-Feldern in config.py.

  GET  /           die Seite (web.Handlers.index ruft SettingsPage.page auf)
  GET  /settings   die Einrichtung, sonst weiter zu /#einstellungen
  POST /settings   {"settings": {NAME: "Wert" | null}} als JSON; was nicht dabei ist, bleibt; null oder leer setzt
                   zurück. Geprüft genau wie panels set (panels.check, panels.check_card), dann in die Datenbank, und
                   main.App baut das Panel sofort neu (_sync_panels). Ein Fehler gibt 400 mit {"error": Satz, "key":
                   NAME oder null}; die Datenbank bleibt, wie sie war.

Eine Entfernung statt drei: "Wie weit" ist RADIUS_KM und nimmt eine früher gesetzte Sichtweite (VIEW_MAX_KM) zurück.
Statistik, seltene Flugzeuge und Notfälle zählen von selbst weiter (SCAN_RADIUS_KM). Beide setzt nur noch panels set.
Koordinaten stehen nie auf der Seite, nur ob es welche gibt.

Schreiben nur als application/json (sonst 415), mit höchstens MAX_BODY Byte (sonst 413) und einem Origin, den die
Handler zulassen (sonst 403): am LAN-Port eine Seite dieses Servers (web.same_origin, web.lan_origin), am Zugang von
außen genau https://<PUBLIC_HOST> (web.make_public_app). Welches Panel gemeint ist, sagt der Resolver der Handler:
am LAN-Port das Panel am LAN-Port, von außen das der Anmeldung.

Skripte und Stil liegen in static/ (preview.js, settings.js, setup.js, location.js, settings.css), nicht in der Seite:
Die Content-Security-Policy (web.SECURITY_HEADERS) lässt nur Dateien vom Server selbst laufen. Die Werte bekommt
settings.js als JSON in data-Attributen. Callsigns und Typen kommen aus ADS-B, also von Fremden: nur textContent."""

import html
import json
import logging
import math
import re
from collections.abc import Mapping
from dataclasses import Field

from aiohttp import web

from .cards import CARDS
from .config import (
    CALM_PRESET,
    CARD_PREFIX,
    INFO_PAGES,
    LAYOUT_NAMES,
    LAYOUTS,
    Config,
    _hours,
    _pages,
    card_off,
    default_text,
    is_owner_key,
    is_panel_key,
    needs_setup,
    panel_fields,
    parse_layout,
    with_new_cards,
)
from .panels import check, check_card
from .web import NO_STORE, Handlers, add, add_static, page_top, read_static, tech_links

log = logging.getLogger("settings")

MAX_BODY = 16 * 1024
STATIC = read_static("settings.css", "settings.js", "setup.js", "location.js")
# Was sich über die Seite stellen lässt: alles außer dem, was nur der Betreiber setzt (Flughafen)
OWN = [f for f in panel_fields() if not f.metadata.get("owner")]
PLACE = ("HOME_LAT", "HOME_LON")                    # stellt die Einrichtung, stehen nie auf der Seite
HIDDEN = (*PLACE, "VIEW_MAX_KM", "SCAN_RADIUS_KM")  # ohne eigenes Feld, siehe oben
FIELDS = (frozenset(f.metadata["env"] for f in OWN)
          | frozenset(f"{CARD_PREFIX}{c.id.upper()}" for c in CARDS))
# Wo ein Feld steht; was hier fehlt, kommt von selbst unter "Erweitert"
WINDOW = ("RADIUS_KM", "VIEW_ONLY", "SHOW_OTHER")
LOOK = ("LAYOUT", "CALM")
LIGHT = ("BRIGHTNESS_DAY", "BRIGHTNESS_EVENING", "QUIET_HOURS", "IDLE_OFF")
ADVANCED = (("Sichtfeld genau", ("VIEW_FROM", "VIEW_TO", "VIEW_MIN_ELEV", "VIEW_MAX_ELEV", "MAX_ALT_M", "HOME_ALT_M")),
            ("Licht", ("DAY_HOURS", "IDLE_OFF_MINUTES")))       # der Rest steht dazwischen unter "Anzeige"
FAR_MAX = 80            # "Wie weit" höchstens, km; für weitere Panels höchstens PANEL_MAX_RADIUS_KM
# Was das Panel zeigt, wenn kein Flug zu sehen ist: Gruppen (Kennung, Name, Satz für die Einrichtung) mit je einem
# Schalter pro Eintrag (Name, Satz, Karten). Verwandte Karten teilen sich einen; gespeichert werden immer die Karten.
ITEMS = (
    ("airport", "Am Flughafen", "Starts, Landungen, Landerichtung und das Wetter am Platz.", (
        ("Starts und Landungen", "Wer gerade startet und wer als Nächstes landet.",
         ("departures", "arrivals", "goaround", "curfew")),
        ("Landerichtung", "Aus welcher Richtung gelandet wird, und wenn sie wechselt.", ("runway", "runway_change")),
        ("Wetter", "Wenn Wolken erklären, warum nichts zu sehen ist.", ("weather",)))),
    ("air", "In der Luft", "Was gleich in dein Fenster fliegt, ein Radar und seltene Flugzeuge.", (
        ("Gleich im Blick", "Wer als Nächstes in dein Fenster fliegt.", ("next",)),
        ("Radar", "Alle Flugzeuge rundum.", ("radar",)),
        ("Seltener Besuch", "Ein seltenes Flugzeug in der Nähe.", ("rare",)),
        ("Notfall in der Nähe", "Kommt vor allem anderen.", ("alert",)))),
    ("sky", "Am Himmel", "Raumstationen, Starlink-Ketten, helle Satelliten und die Sonne.", (
        ("ISS", "Wann die Raumstation sichtbar vorbeizieht.", ("iss",)),
        ("Tiangong", "Wann die chinesische Raumstation sichtbar vorbeizieht.", ("tiangong",)),
        ("Starlink-Kette", "Frisch gestartete Satelliten als Lichterkette.", ("starlink",)),
        ("Helle Satelliten", "Wann ein heller Satellit vorbeizieht.", ("bright",)),
        ("Sonne", "Kurz vor Auf- und Untergang.", ("sunrise", "sunset")))),
    ("extras", "Nebenbei", "Tageszahlen, Sammelalbum, Feiertage und eine Taube.", (
        ("Uhr", "Uhrzeit und Datum.", ("clock",)),
        ("Tageszahlen", "Was heute schon vorbeikam, und wie lange es ruhig ist.", ("scoreboard", "quiet")),
        ("Sammelalbum", "Welche Airlines du schon hattest, und jede neue.", ("pokedex", "new")),
        ("Feiertage", "Weihnachten und Neujahr.", ("santa", "fireworks")),
        ("Spielereien", "Taube und Flugzeug, wenn gar nichts los ist.", ("pigeon", "plane")))),
)
SETUP_KEEPS = ("clock", "alert")        # schaltet die Einrichtung nicht mit ihrer Gruppe ab
INFO_NAMES = {"eta": "Landezeit", "type": "Flugzeugtyp", "alt": "Höhe", "dist": "Entfernung", "callsign": "Flugnummer"}

PAGE = """<main class="page live form-page">
<form id="settings" action="/settings" method="post" novalidate data-state="{state}" data-defaults="{defaults}"
 data-calm="{calm}">
<section class="stage" aria-label="Das Panel">
<div class="device"><img id="f" class="screen" src="/frame.png" alt="Was das Panel gerade zeigt" width="768"
 height="192"></div>
<div class="cap" id="cap"><div class="cap-text"><p class="cap-name" id="cap-name">Lade …</p><p class="hint"
 id="cap-about"></p><button type="button" class="link" id="cap-back" hidden>Zurück zu Live</button></div>
<label class="cap-switch" id="cap-label" hidden><input type="checkbox" role="switch" id="cap-on"></label></div>
</section>
<noscript><p class="error">Die Einstellungen brauchen JavaScript.</p></noscript>
{setup}<div class="cols">
<div>
<section class="sky" aria-labelledby="sky-title">
<div class="section-head"><h2 id="sky-title">In der Nähe</h2><p class="meta" id="sky-meta"></p></div>
<ol class="flights" id="flights"></ol>
<p class="empty" id="flights-empty">Lade Flugzeuge …</p>
<p class="next" id="next"></p>
</section>
<div class="secs" id="einstellungen">
{idle}</div>
</div>
<div class="secs">
{window}{look}{light}{advanced}</div>
</div>
</form>
</main>
<div id="toast" class="toast" role="status" hidden><span id="toast-text"></span><button type="button" id="undo"
 hidden>Rückgängig</button></div>
<footer class="foot"><details><summary>Technik</summary><ul class="tech">{links}</ul></details></footer>
</body>
</html>
"""
SECTION = """<details class="more" id="sec-{id}">
<summary><span><span class="more-name">{name}</span><span class="hint" id="sum-{id}"></span></span></summary>
<div class="more-body">
{body}</div>
</details>
"""
IDLE = """<p class="hint">Flüge kommen immer zuerst. Schalte einzeln ein, was du sonst sehen magst. Tippe auf einen
Namen, um es oben auf dem Panel zu sehen.</p>
"""
COMPASS = """<p class="hint" id="drag-hint">Zieh die zwei Griffe dorthin, wo dein Blick links und rechts endet.</p>
<svg id="compass" class="compass" viewBox="-170 -170 340 340" role="group"
 aria-label="Sichtfeld und Flugzeuge von oben, Norden oben"></svg>
<p class="count" id="count"></p>
<p class="hint center" id="view-text"></p>
<div class="why" id="why"><p id="why-plane"></p><p class="hint" id="why-text"></p><div class="pair" id="why-edges"
 hidden><button type="button" class="ghost" data-edge="VIEW_FROM">Steht genau am linken Rand</button><button
 type="button" class="ghost" data-edge="VIEW_TO">Steht genau am rechten Rand</button></div></div>
<div class="pair mid"><button type="button" class="ghost" id="round">Rundum</button><a class="ghost wide"
 href="/settings?setup=1">Standort ändern</a></div>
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
<div class="done-links"><a class="save wide" href="/">Zum Panel</a>
<a class="ghost wide" href="/#einstellungen">Weitere Einstellungen</a></div>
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

class Refused(ValueError):
    """Was nicht gespeichert wird: der Satz für die Seite und, wenn sie es als Feld zeigt, der Name dazu."""

    def __init__(self, message: str, key: str | None = None):
        super().__init__(message)
        self.key = key


class SettingsPage:
    """Seite und Speichern für das Panel, das die Handler h auflösen, mit ihrer Origin-Regel."""

    def __init__(self, h: Handlers):
        self.h = h

    def add_routes(self, web_app: web.Application, kind: str | None = None) -> None:
        """Seite, Speichern, Skript und Stil; am Zugang von außen mit der Identitätsklasse kind (email)."""
        add(web_app, "GET", "/settings", self.get, kind)
        add(web_app, "POST", "/settings", self.post, kind)
        add_static(web_app, STATIC, kind)
        self.h.page = self.page

    def _stored(self, pid: str) -> dict:
        row = self.h.app.db.panel_get(pid)
        return row["settings"] if row else {}

    async def page(self, req: web.Request) -> web.Response:
        p = self.h.panel(req)
        text = render(self._stored(p.id), p.cfg, remote=p.id != self.h.app.server_cfg.lan_panel, links=self.h.links)
        return web.Response(text=text, content_type="text/html", headers=NO_STORE)

    async def get(self, req: web.Request) -> web.Response:
        stored = self._stored(self.h.panel(req).id)
        if "setup" in req.query or (needs_setup(stored) and "all" not in req.query):
            return web.Response(text=render_setup(stored), content_type="text/html", headers=NO_STORE)
        return web.Response(status=302, headers={"Location": "/#einstellungen", **NO_STORE})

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
SCRIPTS = (STYLE + '<script src="/static/preview.js" defer></script>\n'
           '<script src="/static/settings.js" defer></script>\n')
SETUP_SCRIPTS = (STYLE + '<script src="/static/location.js" defer></script>\n'
                 '<script src="/static/setup.js" defer></script>\n')


def render(settings: Mapping[str, object], cfg: Config, remote: bool = False, links: tuple[str, ...] = ()) -> str:
    """Die Seite zu den gespeicherten Werten eines Panels (roh, wie sie in der Datenbank stehen). cfg: was für es
    gilt, für geschätzte Standardwerte. remote: ein weiteres Panel, mit der Grenze PANEL_MAX_RADIUS_KM."""
    settings = with_new_cards({k.strip().upper(): v for k, v in settings.items()})
    if not _raw(settings.get("HOME_ALT_M")):
        est = {"HOME_ALT_M": f"{cfg.home_alt_m:g}"}
    else:
        est = {}
    rows = {f.metadata["env"]: _field(f, settings, est.get(f.metadata["env"]))
            for f in OWN if f.metadata["env"] not in (*HIDDEN, "RADIUS_KM", "VIEW_ONLY")}
    rows["RADIUS_KM"], rows["VIEW_ONLY"] = _far(settings, cfg, remote), _which(settings)

    def take(keys: tuple[str, ...]) -> str:
        return "".join(rows.pop(k) for k in keys)

    def section(sid: str, name: str, body: str) -> str:
        return SECTION.format(id=sid, name=html.escape(name), body=body)

    far, which, other = (take((k,)) for k in WINDOW)
    window = (COMPASS + which + far
              + _segment("in-the-way", "Was steht im Weg?", (("0", "Freie Sicht"), ("10", "Bäume, Dächer"),
                                                             ("25", "Hohe Häuser")), "")
              + '<p class="hint" id="way-text"></p>\n'
              + _switch("high", "Auch hohe Überflüge", "Flugzeuge in Reiseflughöhe, die hier nicht landen.") + other)
    look, light = take(LOOK), take(LIGHT)
    exact, exact_light = ((name, take(keys)) for name, keys in ADVANCED)
    groups = (exact, ("Anzeige", "".join(rows.values())), exact_light)
    advanced = '<p class="hint">Ein leeres Feld hat den Standardwert, der grau darin steht.</p>\n' + "".join(
        f'<section class="group"><h3>{html.escape(name)}</h3>\n<div class="grid">\n{body}</div></section>\n'
        for name, body in groups) + ('<button type="button" class="ghost wide" id="reset">Anzeige und Licht auf '
                                     'Standard</button>\n')
    state = {f.metadata["env"]: _canon(f, _raw(settings.get(f.metadata["env"]))) for f in OWN
             if f.metadata["env"] not in PLACE and _raw(settings.get(f.metadata["env"]))}
    state |= {k: "0" for k in (f"{CARD_PREFIX}{c.id.upper()}" for c in CARDS) if card_off(settings.get(k))}
    defaults = {f.metadata["env"]: default_text(f) for f in OWN if f.metadata["env"] not in PLACE} | est
    calm = {f.metadata["env"]: _text_of(CALM_PRESET[f.name]) for f in OWN if f.name in CALM_PRESET}
    setup = ('<a class="setup-link" href="/settings?setup=1">Panel einrichten</a>\n' if needs_setup(settings) else "")
    return (page_top("flightpanel", SCRIPTS, ("#einstellungen", "Einstellungen"))
            + PAGE.format(state=_json(state), defaults=_json(defaults), calm=_json(calm), setup=setup,
                          idle=section("idle", "Wenn kein Flug zu sehen ist", IDLE + _items(settings)),
                          window=section("window", "Fenster und Flugzeuge", window),
                          look=section("look", "Darstellung", look), light=section("light", "Licht", light),
                          advanced=section("adv", "Erweitert", advanced), links=tech_links(links)))


def _json(doc: dict) -> str:
    return html.escape(json.dumps(doc, ensure_ascii=False))


def _text_of(v) -> str:
    """Ein Wert aus CALM_PRESET, so wie man ihn setzen würde."""
    return str(int(v)) if isinstance(v, bool) else ",".join(v) if isinstance(v, tuple) else str(v)


def _canon(f: Field, raw: str) -> str:
    """Ein gespeicherter Wert in der Schreibweise, in der settings.js ihn schriebe ("8:00-19:00" -> "08:00-19:00",
    "true" -> "1"); Unlesbares bleibt, wie es ist."""
    parse = f.metadata["parse"]
    if isinstance(f.default, bool):
        return "1" if parse(raw) else "0"
    if parse is parse_layout:
        return _layout(raw) or raw
    if parse is _hours:
        times = [_hhmm(t) for t in _parts(raw, "-")]
        return "-".join(times) if len(times) == 2 and all(times) else raw
    if parse is _pages:
        return ",".join(_parts(raw))
    return raw


def _number(raw: str, default: float) -> float:
    try:
        v = float(raw)
    except ValueError:
        return default
    return v if math.isfinite(v) else default


def _far(settings: Mapping[str, object], cfg: Config, remote: bool) -> str:
    """"Wie weit" (RADIUS_KM) als Regler in 5-km-Schritten; ein krummer oder größerer Wert von früher passt auch."""
    km = _number(_raw(settings.get("RADIUS_KM")), cfg.radius_km)
    top = min(FAR_MAX, cfg.panel_max_radius_km) if remote else max(FAR_MAX, km)
    step = 5 if km % 5 == 0 and top % 5 == 0 else 1
    return (f'<div class="field" id="row-RADIUS_KM">\n<div class="label-row"><label class="label" for="f-RADIUS_KM">'
            f'Wie weit</label><output class="level" for="f-RADIUS_KM" id="out-RADIUS_KM"></output></div>\n'
            f'<p class="hint" id="hint-RADIUS_KM">Tageszahlen, seltene Flugzeuge und Notfälle zählen von selbst '
            f'bis {max(cfg.scan_radius_km, km):g} km.</p>\n'
            f'<input type="range" id="f-RADIUS_KM" data-key="RADIUS_KM" data-scan="{cfg.scan_radius_km:g}" '
            f'min="5" max="{top:g}" step="{step}" value="{km:g}" aria-describedby="err-RADIUS_KM hint-RADIUS_KM">\n'
            f'<p class="error" id="err-RADIUS_KM" hidden></p>\n</div>\n')


def _which(settings: Mapping[str, object]) -> str:
    raw = _raw(settings.get("VIEW_ONLY"))
    f = next(f for f in OWN if f.metadata["env"] == "VIEW_ONLY")
    value = _canon(f, raw) if raw else default_text(f)
    return (f'<div id="row-VIEW_ONLY">{_segment("which", f.metadata["ui"].label, WHICH, value)}'
            f'<input type="hidden" id="f-VIEW_ONLY" data-key="VIEW_ONLY" value="{value}">\n'
            f'<p class="hint" id="which-text"></p>\n<p class="error" id="err-VIEW_ONLY" hidden></p></div>\n')


WHICH = (("1", "Nur was ich sehe"), ("0", "Alles ringsum"))


def _segment(name: str, label: str, options: tuple[tuple[str, str], ...], value: str) -> str:
    """Eine Auswahl aus zwei oder drei Möglichkeiten nebeneinander."""
    return (f'<div class="field"><p class="label" id="label-{name}">{html.escape(label)}</p>'
            f'<div class="segmented" role="radiogroup" aria-labelledby="label-{name}" id="{name}">' + "".join(
                f'<label class="seg"><input type="radio" name="{name}" value="{v}"{" checked" if v == value else ""}>'
                f'<span>{html.escape(text)}</span></label>' for v, text in options) + '</div></div>\n')


def _switch(sid: str, label: str, hint: str) -> str:
    """Ein Schalter ohne eigenes Feld: settings.js stellt damit einen Wert von "Erweitert"."""
    return (f'<div class="field switch-field"><label class="switch"><span class="switch-text"><span class="label" '
            f'id="label-{sid}">{html.escape(label)}</span><span class="hint" id="hint-{sid}">{html.escape(hint)}</span>'
            f'</span><input type="checkbox" role="switch" id="{sid}" aria-labelledby="label-{sid}" '
            f'aria-describedby="hint-{sid}"></label></div>\n')


def _items(settings: Mapping[str, object]) -> str:
    """Ein Schalter je Eintrag, an, sobald eine seiner Karten an ist. data-cards nennt sie."""
    out = []
    for gid, title, _, items in ITEMS:
        rows = []
        for name, about, cards in items:
            keys = [f"{CARD_PREFIX}{c.upper()}" for c in cards]
            on = any(not card_off(settings.get(k)) for k in keys)
            iid = cards[0]
            rows.append(f'<div class="item"><button type="button" data-look="{iid}" aria-pressed="false">'
                        f'<span id="name-{iid}">{html.escape(name)}</span><span class="note" id="note-{iid}"></span>'
                        f'</button><label><input type="checkbox" role="switch" id="on-{iid}" '
                        f'data-cards="{" ".join(keys)}" data-about="{html.escape(about)}" '
                        f'aria-labelledby="name-{iid}"{" checked" if on else ""}></label></div>\n')
        out.append(f'<div class="group-head"><h3 id="g-{gid}">{html.escape(title)}</h3><button type="button" '
                   f'class="link" data-group="{gid}" aria-describedby="g-{gid}">Alle aus</button></div>\n'
                   f'<div class="rows" role="group" aria-labelledby="g-{gid}" id="rows-{gid}">\n'
                   + "".join(rows) + "</div>\n")
    return "".join(out)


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
    page = SETUP.format(place=place, view=view, dial=dial, themes=_themes(with_new_cards(settings)))
    page = page.replace('id="setup" class', f'id="setup" data-place="{int({"HOME_LAT", "HOME_LON"} <= have)}" '
                        f'data-view="{int("VIEW_FROM" in have)}" class', 1)
    return page_top("flightpanel · Einrichten", SETUP_SCRIPTS, ("/", "Zum Panel")) + page


def _themes(settings: Mapping[str, object]) -> str:
    """Für die Einrichtung ein Schalter je Gruppe (ITEMS): an, sobald eine ihrer Karten an ist. Uhr und Notfall
    bleiben, wie sie sind."""
    out = []
    for gid, title, about, items in ITEMS:
        keys = [f"{CARD_PREFIX}{c.upper()}" for _, _, cards in items for c in cards if c not in SETUP_KEEPS]
        on = any(not card_off(settings.get(k)) for k in keys)
        out.append(f'<div class="field switch-field theme"><label class="switch"><span class="switch-text">'
                   f'<span class="label" id="theme-{gid}">{html.escape(title)}</span>'
                   f'<span class="hint" id="about-{gid}">{html.escape(about)}</span></span>'
                   f'<input type="checkbox" role="switch" data-cards="{" ".join(keys)}" '
                   f'aria-labelledby="theme-{gid}" aria-describedby="about-{gid}"{" checked" if on else ""}>'
                   f'</label></div>\n')
    return "".join(out)


def _field(f: Field, settings: Mapping[str, object], estimate: str | None = None) -> str:
    """Ein Feld mit Name, Satz dazu und dem passenden Bedienelement. Leer heißt Standard: Textfelder zeigen ihn (oder
    estimate, was ohne Angabe gilt) als Platzhalter, alle anderen als Wert; settings.js schickt null, solange er gilt.
    Kommazahlen mit Punkt, darum die normale Tastatur und nicht die für Zahlen."""
    key = f.metadata["env"]
    ui = f.metadata["ui"]
    raw = _raw(settings.get(key))
    parse = f.metadata["parse"]
    esc = html.escape
    hint = f'<p class="hint" id="hint-{key}">{esc(ui.hint)}</p>\n' if ui.hint else ""
    described = f"err-{key}" + (f" hint-{key}" if ui.hint else "")
    error = f'<p class="error" id="err-{key}" hidden></p>\n'
    hidden = f'<input type="hidden" id="f-{key}" data-key="{key}" value="{esc(raw)}">\n'
    head = f'<div class="field" id="row-{key}">\n'
    group_label = f'<p class="label" id="label-{key}">{esc(ui.label)}</p>\n{hint}'
    if isinstance(f.default, bool):
        on = parse(raw) if raw else f.default
        return (f'<div class="field switch-field" id="row-{key}">\n<label class="switch">'
                f'<span class="switch-text"><span class="label" id="label-{key}">{esc(ui.label)}</span>'
                f'{_span_hint(ui.hint, key)}</span><input type="checkbox" role="switch" '
                f'id="f-{key}" data-key="{key}" '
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
                f'<input type="range" id="f-{key}" data-key="{key}" min="{lo:g}" '
                f'max="{hi:g}" step="{step:g}" value="{esc(raw or default_text(f))}" aria-describedby="{described}">\n'
                f'{error}</div>\n')
    digits = ' inputmode="numeric"' if type(f.default) is int else ""      # nur ganze Zahlen ab 0
    unit = f'<span class="unit" aria-hidden="true">{esc(ui.unit)}</span>' if ui.unit else ""
    return (f'{head}<label class="label" for="f-{key}">{esc(ui.label)}</label>\n{hint}'
            f'<div class="input{" has-unit" if ui.unit else ""}"><input type="text" id="f-{key}" name="{key}" '
            f'data-key="{key}" value="{esc(raw)}" placeholder="{esc(estimate or _placeholder(f))}" autocomplete="off" '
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


def _raw(v) -> str:
    """Ein gespeicherter Wert als Text (eine Zahl aus einer Handänderung wie ihr Text)."""
    return "" if v is None else str(v).strip()

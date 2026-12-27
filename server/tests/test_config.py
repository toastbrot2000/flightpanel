"""Einstellungen: Server-Felder aus der Umgebung, Panel-Felder wie aus der Datenbank (for_panel):
Typen, Defaults, Karten-Schalter, Heimatflughafen."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from conftest import DATA, make_cfg
from flightpanel.config import (
    Config,
    card_off,
    default_text,
    in_hours,
    is_panel_key,
    panel_fields,
    panel_id,
    panel_settings_from_env,
    too_far,
)


def env(**kw):
    return {"DATA_DIR": DATA, **{k: str(v) for k, v in kw.items()}}


def cfg(**kw):
    """Server-Felder aus der Umgebung, Panel-Felder wie aus der Datenbank, beides geprüft wie .env."""
    panel = {k: str(v) for k, v in kw.items() if is_panel_key(k)}
    server = {k: str(v) for k, v in kw.items() if not is_panel_key(k)}
    return Config.for_panel(Config.from_env(env(**server)), panel)


def test_types_and_empty_values():
    c = cfg(HOME_LAT="52.5", POLL_INTERVAL="20", VIEW_ONLY="1", SHOW_OTHER="0", LAYOUT="c", SOURCE="OpenSky",
            QUIET_HOURS="22:30-06:00", MAX_ALT_M="")
    assert c.home_lat == 52.5 and c.poll_interval == 20 and c.view_only and not c.show_other
    assert c.layout == "C" and c.source == "opensky" and c.quiet_hours == (22 * 60 + 30, 6 * 60)
    assert c.max_alt_m == Config.max_alt_m                  # leer zählt wie nicht gesetzt


def test_statistics_and_rare_aircraft_reach_80_km_unless_set():
    """"Wie weit" gilt für Flüge; Statistik, Seltenes und Notfälle zählen ohne eigene Angabe von selbst weiter."""
    assert cfg(RADIUS_KM=25).scan_radius_km == 80
    assert cfg(RADIUS_KM=100).scan_radius_km == 100
    assert cfg(RADIUS_KM=25, SCAN_RADIUS_KM=30).scan_radius_km == 30           # früher gesetzt: gilt weiter
    assert cfg(RADIUS_KM=25, SCAN_RADIUS_KM=80).fetch_radius_km == 80


def test_bad_value_names_the_variable():
    with pytest.raises(ValueError, match="POLL_INTERVAL"):
        Config.from_env(env(POLL_INTERVAL="oft"))
    with pytest.raises(ValueError, match="LAYOUT"):
        cfg(LAYOUT="D")


def test_bad_value_message_has_one_format_for_env_and_panel():
    """Server- und Panel-Einstellungen melden Fehler gleich: NAME='roh': Grund des Parsers."""
    with pytest.raises(ValueError) as server:
        Config.from_env(env(POLL_INTERVAL="1"))
    with pytest.raises(ValueError) as panel:
        Config.for_panel(Config.from_env(env()), {"PAGE_SECONDS": "0"})
    assert str(server.value) == "POLL_INTERVAL='1': mindestens 5"
    assert str(panel.value) == "PAGE_SECONDS='0': erlaubt: 1 bis 86400"


def test_layout_auto_is_c():
    """Früher hieß C ohne Logo Layout A; jetzt bekommt es einen Platzhalter. auto aus
    älteren Fassungen ist dasselbe wie C."""
    assert cfg(LAYOUT="auto").layout == "C"
    assert cfg().layout == "C"


def test_cards_switched_off_one_by_one():
    c = cfg(CARD_PLANE="0", CARD_PIGEON="false", CARD_CLOCK="1", CARD_RADAR="")
    assert c.cards_off == {"plane", "pigeon"}
    assert Config.for_panel(c, {}).cards_off == {"plane", "pigeon"}          # ohne CARD-Zeile: wie vorher


def test_home_airport_from_airport_list():
    ber = Config.from_env(env())
    assert (ber.local_airport_iata, ber.metar_station) == ("BER", "EDDB")
    muc = Config.from_env(env(LOCAL_AIRPORT_IATA="muc"))
    assert muc.local_airport_iata == "MUC" and muc.metar_station == "EDDM"
    assert abs(muc.airport_lat - 48.35) < 0.05 and abs(muc.airport_lon - 11.79) < 0.05
    own = Config.from_env(env(LOCAL_AIRPORT_IATA="MUC", AIRPORT_LAT="48.0", AIRPORT_LON="11.0", METAR_STATION="X"))
    assert (own.airport_lat, own.airport_lon, own.metar_station) == (48.0, 11.0, "X")
    with pytest.raises(ValueError, match="AIRPORT_LAT"):
        Config.from_env(env(LOCAL_AIRPORT_IATA="QQQ"))


def test_a_new_card_stays_off_with_the_switch_it_joined():
    from flightpanel.settings import _items, render
    off = {"CARD_DEPARTURES": "0", "CARD_ARRIVALS": "0", "CARD_CURFEW": "0"}
    assert "goaround" in Config.for_panel(Config(), off).cards_off
    assert "goaround" not in Config.for_panel(Config(), {"CARD_DEPARTURES": "0"}).cards_off
    assert "goaround" not in Config.for_panel(Config(), {**off, "CARD_GOAROUND": "1"}).cards_off
    assert '"CARD_GOAROUND": "0"' in render(off, Config()).replace("&quot;", '"')
    assert 'id="on-departures"' in _items(off)


def test_brightness_schedule():
    c = Config(day_hours=(8 * 60, 19 * 60), quiet_hours=(23 * 60, 6 * 60 + 30), brightness_day=90,
               brightness_evening=35)
    at = lambda h, m=0: c.brightness(datetime(2026, 10, 10, h, m).timestamp())   # noqa: E731
    assert (at(12), at(20), at(23, 30), at(6, 29), at(6, 30)) == (90, 35, 0, 0, 35)
    assert in_hours((23 * 60, 60), 0) and not in_hours((23 * 60, 60), 120)


def test_calm_mode_sets_defaults_explicit_values_win():
    calm = cfg(CALM="1")
    assert (calm.page_seconds, calm.flight_seconds, calm.idle_seconds, calm.blink) == (10, 20, 30, False)
    assert calm.info_pages == ("eta", "alt")
    own = cfg(CALM="1", PAGE_SECONDS="6", BLINK="1", INFO_PAGES="alt, eta")
    assert (own.page_seconds, own.blink, own.info_pages, own.idle_seconds) == (6, True, ("alt", "eta"), 30)
    normal = cfg()
    assert (normal.page_seconds, normal.flight_seconds, normal.blink) == (4, 0, True)
    assert normal.info_pages == ("eta", "alt", "dist", "callsign")
    with pytest.raises(ValueError, match="INFO_PAGES"):
        cfg(INFO_PAGES="eta,wetter")


def test_airport_height_and_station_checks(caplog):
    muc = Config.from_env(env(LOCAL_AIRPORT_IATA="MUC"))
    assert muc.airport_alt_m == 453                         # Höhe aus airports.json
    with caplog.at_level("WARNING"):
        Config.from_env(env(LOCAL_AIRPORT_IATA="HAM", AIRPORT_LAT="52.3667", AIRPORT_LON="13.5033",
                            METAR_STATION="EDDB"))           # alte .env nach dem Umzug
    assert "km von HAM" in caplog.text and "METAR_STATION=EDDB" in caplog.text
    elsewhere = Config.from_env(env(LOCAL_AIRPORT_IATA="QQQ", AIRPORT_LAT="50", AIRPORT_LON="10"))
    assert not elsewhere.metar                              # ohne Station kein Wetter statt Berliner Wetter


def test_values_out_of_range_and_old_names(caplog):
    for name, value in (("PAGE_SECONDS", "0"), ("IDLE_SECONDS", "-5"), ("IDLE_CLOCK_SHARE", "2"),
                        ("BRIGHTNESS_DAY", "300")):
        with pytest.raises(ValueError, match=name):
            cfg(**{name: value})
    with caplog.at_level("WARNING"):
        Config.from_env(env(IDLE_OFF="1"))
        assert "IDLE_OFF" not in caplog.text                    # der heutige Schalter: keine Warnung
        Config.from_env(env(IDLE_OFF="pigeon", LOGO_URL="x"))
        cfg(CALM="1", PAGE_SECONDS="4")
    assert "IDLE_OFF=pigeon" in caplog.text and "LOGO_URL gibt es nicht mehr" in caplog.text
    assert "PAGE_SECONDS=4" in caplog.text


def test_env_panel_keys_are_not_server_settings():
    """Standort und Co. stehen nicht mehr in .env: from_env lässt sie auf dem Default,
    panel_settings_from_env sammelt sie für die einmalige Übernahme (Karten nur, wenn aus)."""
    e = env(HOME_LAT="51.0", VIEW_FROM="110", CARD_PIGEON="0", CARD_CLOCK="1", CARD_RADAR="", POLL_INTERVAL="30")
    c = Config.from_env(e)
    assert c.home_lat == Config.home_lat and c.view_from == 0 and c.cards_off == frozenset() and c.poll_interval == 30
    assert panel_settings_from_env(e) == {"HOME_LAT": "51.0", "VIEW_FROM": "110", "CARD_PIGEON": "0"}
    assert c.lan_panel == "home" and Config.from_env(env(LAN_PANEL="wohnzimmer")).lan_panel == "wohnzimmer"


def test_lan_panel_follows_the_panel_id_rule():
    assert Config.from_env(env(LAN_PANEL="wohnzimmer")).lan_panel == "wohnzimmer"
    with pytest.raises(ValueError, match="LAN_PANEL"):
        Config.from_env(env(LAN_PANEL="Wohnzimmer"))
    with pytest.raises(ValueError):
        panel_id("wohnzimmer\n")                    # $ allein ließe einen Zeilenumbruch am Ende durch


def test_for_panel_rejects_what_is_not_a_panel_setting():
    with pytest.raises(ValueError, match="keine Panel-Einstellung: DATA_DIR, POLL_INTERVAL"):
        Config.for_panel(Config.from_env(env()), {"POLL_INTERVAL": "5", "DATA_DIR": "/x", "HOME_LAT": "1"})
    with pytest.raises(ValueError, match="HOME_LAT='hier'"):
        Config.for_panel(Config.from_env(env()), {"HOME_LAT": "hier"})


def test_for_panel_with_a_problem_list_skips_what_does_not_fit():
    """Für den Server, der lieber mit dem Rest startet als gar nicht: Unbekanntes und Ungültiges bleibt weg und steht
    mit Grund in der Liste, alles andere gilt. Ohne Liste bricht for_panel ab wie bisher (panels.py bleibt streng)."""
    server = Config.from_env(env())
    problems = []
    c = Config.for_panel(server, {"HOME_LAT": "95", "OLD_SETTING": "1", "VIEW_FROM": "45", "RADIUS_KM": "25",
                                  "CARD_PIGEON": "0"}, problems)
    assert (c.home_lat, c.view_from, c.radius_km, c.scan_radius_km, c.cards_off) == (52.52, 45, 25, 80, {"pigeon"})
    assert dict(problems) == {"HOME_LAT": "HOME_LAT='95': erlaubt: -90 bis 90",
                              "OLD_SETTING": "OLD_SETTING: keine Panel-Einstellung"}
    with pytest.raises(ValueError, match="keine Panel-Einstellung: OLD_SETTING"):
        Config.for_panel(server, {"OLD_SETTING": "1"})


def test_a_number_stored_by_hand_counts_like_its_text():
    """In der Datenbank stehen Texte. Eine Zahl aus einer Handänderung (json_set mit 51.5 statt '51.5') darf den
    Start nicht an einem AttributeError scheitern lassen: Sie gilt wie ihr Text."""
    c = Config.for_panel(Config.from_env(env()), {"HOME_LAT": 51.5, "BLINK": False, "CARD_PIGEON": 0, "LAYOUT": None})
    assert (c.home_lat, c.blink, c.cards_off, c.layout) == (51.5, False, {"pigeon"}, "C")


def test_panel_fields_carry_group_text_and_a_default_to_type_in():
    by_env = {f.metadata["env"]: f for f in panel_fields()}
    assert {"HOME_LAT", "VIEW_FROM", "LAYOUT", "QUIET_HOURS", "IDLE_CLOCK_SHARE"} <= set(by_env)
    assert "POLL_INTERVAL" not in by_env and "WIDTH" not in by_env
    assert all(len(f.metadata["panel"]) == 2 and f.metadata["panel"][1] for f in panel_fields())
    assert default_text(by_env["QUIET_HOURS"]) == "00:00-06:30" and default_text(by_env["BLINK"]) == "1"
    assert default_text(by_env["INFO_PAGES"]) == "eta,alt,dist,callsign"
    assert default_text(by_env["HOME_LAT"]) == "52.52"
    assert is_panel_key("CARD_PIGEON") and not is_panel_key("CARD_") and not is_panel_key("TZ")


def test_default_text_of_every_panel_field_parses_back_to_the_default():
    """Was als Default zum Eintippen steht, ergibt beim Setzen wieder den Default."""
    server = Config.from_env(env())
    assert Config.for_panel(server, {f.metadata["env"]: default_text(f) for f in panel_fields()}) == server


@pytest.mark.parametrize(("name", "raw", "why"), [
    ("HOME_LAT", "nan", "erlaubt: -90 bis 90"),
    ("HOME_LAT", "95", "erlaubt: -90 bis 90"),
    ("HOME_LAT", "inf", "erlaubt: -90 bis 90"),
    ("HOME_LON", "-500", "erlaubt: -180 bis 180"),
    ("HOME_ALT_M", "-1e9", "erlaubt: -500 bis 10000"),
    ("RADIUS_KM", "-5", "erlaubt: über 0 bis 1000"),
    ("RADIUS_KM", "0", "erlaubt: über 0 bis 1000"),
    ("RADIUS_KM", "1e12", "erlaubt: über 0 bis 1000"),
    ("SCAN_RADIUS_KM", "0", "erlaubt: über 0 bis 1000"),
    ("MAX_ALT_M", "20001", "erlaubt: -500 bis 20000"),
    ("VIEW_FROM", "nan", "erlaubt: 0 bis 360"),
    ("VIEW_TO", "361", "erlaubt: 0 bis 360"),
    ("VIEW_MIN_ELEV", "-91", "erlaubt: -90 bis 90"),
    ("VIEW_MAX_ELEV", "-inf", "erlaubt: -90 bis 90"),
    ("VIEW_MAX_KM", "-1", "erlaubt: über 0 bis 1000"),
    ("MAX_FLIGHTS", "99999999", "erlaubt: 1 bis 10"),
])
def test_numbers_that_cannot_work_are_refused_with_the_name(name, raw, why):
    """nan, inf und Unsinn wie Breite 95 oder ein Radius von 10^12 km kämen sonst in die Datenbank und
    zerlegten danach Abruf (bbox) oder Bild. Der Fehler nennt die Einstellung wie bei jedem anderen Wert."""
    with pytest.raises(ValueError) as refused:
        Config.for_panel(Config.from_env(env()), {name: raw})
    assert str(refused.value) == f"{name}={raw!r}: {why}"


@pytest.mark.parametrize(("name", "raw", "why"), [
    ("HOME_LAT", "52,52", "keine Zahl; mit Punkt statt Komma: 52.52"),
    ("IDLE_CLOCK_SHARE", "0,5", "keine Zahl; mit Punkt statt Komma: 0.5"),
    ("HOME_LAT", "52,5,2", "keine Zahl"),
    ("VIEW_MAX_KM", "weit", "keine Zahl"),
    ("MAX_FLIGHTS", "2.5", "keine ganze Zahl"),
    ("PAGE_SECONDS", "vier", "keine ganze Zahl"),
    ("QUIET_HOURS", "22 bis 6", "erwartet von-bis, etwa 08:00-19:00"),
    ("DAY_HOURS", "8-19", "erwartet von-bis, etwa 08:00-19:00"),
])
def test_what_is_no_number_is_named_in_german(name, raw, why):
    """Die Einstellungsseite zeigt den Satz am Feld, auf dem Telefon: kein "could not convert string to float".
    Das Komma statt des Punkts ist dort der häufigste Fehler (deutsche Tastatur), der Satz nennt die Schreibweise."""
    with pytest.raises(ValueError) as refused:
        Config.for_panel(Config.from_env(env()), {name: raw})
    assert str(refused.value) == f"{name}={raw!r}: {why}"


def test_a_card_is_off_with_any_false_value_and_on_when_empty():
    assert [card_off(v) for v in ("0", "false", "aus", " 0 ", 0)] == [True] * 5
    assert [card_off(v) for v in ("1", "true", "on", "", "  ", None)] == [False] * 6


@pytest.mark.parametrize(("name", "raw"), [("AIRPORT_LAT", "nan"), ("AIRPORT_LAT", "91"), ("AIRPORT_LON", "-inf"),
                                           ("AIRPORT_LON", "181"), ("RUNWAY_COURSE", "inf"), ("RUNWAY_COURSE", "-1"),
                                           ("RUNWAY_COURSE", "361")])
def test_airport_position_and_runway_course_have_the_same_bounds(name, raw):
    with pytest.raises(ValueError, match=f"^{name}="):
        Config.from_env(env(**{name: raw}))


def test_the_bounds_are_generous():
    """Was heute irgendwo sinnvoll eingestellt ist, bleibt erlaubt, auch an den Rändern."""
    c = cfg(HOME_LAT="-90", HOME_LON="180", HOME_ALT_M="-500", RADIUS_KM="1000", SCAN_RADIUS_KM="0.5",
            MAX_ALT_M="20000", VIEW_FROM="0", VIEW_TO="360", VIEW_MIN_ELEV="-90", VIEW_MAX_ELEV="90",
            VIEW_MAX_KM="1000", MAX_FLIGHTS="10")
    assert (c.home_lat, c.home_lon, c.home_alt_m, c.radius_km, c.scan_radius_km, c.max_alt_m) == (
        -90, 180, -500, 1000, 0.5, 20000)
    assert (c.view_from, c.view_to, c.view_min_elev, c.view_max_elev, c.view_max_km, c.max_flights) == (
        0, 360, -90, 90, 1000, 10)
    assert cfg(HOME_ALT_M="10000", MAX_ALT_M="-500").home_alt_m == 10000
    day = cfg(PAGE_SECONDS="86400", FLIGHT_SECONDS="86400", IDLE_SECONDS="86400")       # Sekunden: bis zu einem Tag
    assert (day.page_seconds, day.flight_seconds, day.idle_seconds) == (86400, 86400, 86400)
    with pytest.raises(ValueError, match=r"^IDLE_SECONDS='86401': erlaubt: 1 bis 86400$"):
        cfg(IDLE_SECONDS="86401")
    far = Config.from_env(env(LOCAL_AIRPORT_IATA="QQQ", AIRPORT_LAT="-90", AIRPORT_LON="-180", RUNWAY_COURSE="360"))
    assert (far.airport_lat, far.airport_lon, far.runway_course) == (-90, -180, 360)


def test_added_panels_have_a_bounded_radius():
    """Ein Abruf deckt alle Panels ab: Weitere Panels (für Freunde) rufen höchstens PANEL_MAX_RADIUS_KM weit ab.
    Das Panel am LAN-Port nicht (remote=False): Wer für sich allein betreibt, bestimmt selbst."""
    server = make_cfg()
    assert Config.for_panel(server, {"RADIUS_KM": "80"}, remote=True).radius_km == 80
    with pytest.raises(ValueError, match=r"RADIUS_KM='81': für weitere Panels höchstens 80 km \(PANEL_MAX_RADIUS_KM\)"):
        Config.for_panel(server, {"RADIUS_KM": "81"}, remote=True)
    with pytest.raises(ValueError, match="SCAN_RADIUS_KM='200'"):
        Config.for_panel(server, {"SCAN_RADIUS_KM": "200"}, remote=True)
    assert Config.for_panel(server, {"RADIUS_KM": "200"}).radius_km == 200
    problems: list[tuple[str, str]] = []
    tolerant = Config.for_panel(server, {"RADIUS_KM": "200", "VIEW_FROM": "90"}, problems, remote=True)
    assert tolerant.radius_km == server.radius_km and tolerant.view_from == 90
    assert [k for k, _ in problems] == ["RADIUS_KM"]
    small = replace(server, panel_max_radius_km=30)
    assert Config.for_panel(small, {}, remote=True).fetch_radius_km == 30          # auch der Default bleibt drunter


def test_added_panels_stay_near_the_airport():
    server = make_cfg()                                                              # BER
    near = Config.for_panel(server, {"HOME_LAT": "52.40", "HOME_LON": "14.05"}, remote=True)
    assert too_far(server, near) is None
    munich = Config.for_panel(server, {"HOME_LAT": "48.35", "HOME_LON": "11.79"}, remote=True)
    why = too_far(server, munich)
    assert "PANEL_MAX_KM" in why and "BER" in why and "km" in why
    assert too_far(replace(server, panel_max_km=500), munich) is None


def test_the_limits_are_server_settings():
    cfg = Config.from_env({"PANEL_MAX_KM": "30", "PANEL_MAX_RADIUS_KM": "50", "DATA_DIR": DATA})
    assert (cfg.panel_max_km, cfg.panel_max_radius_km) == (30, 50)
    with pytest.raises(ValueError, match="keine Panel-Einstellung: PANEL_MAX_KM"):
        Config.for_panel(cfg, {"PANEL_MAX_KM": "999"})


PUBLIC = {"PUBLIC_PORT": "8081", "ACCESS_TEAM": "Beispiel", "ACCESS_AUD": "a" * 64,
          "PUBLIC_HOST": "flightpanel.example.com"}


def test_the_public_listener_is_off_by_default():
    cfg = Config.from_env({"DATA_DIR": DATA})
    assert not cfg.public and not cfg.settings_page and cfg.lan_hosts == ()


def test_the_public_listener_needs_all_four_settings():
    cfg = Config.from_env({**PUBLIC, "DATA_DIR": DATA})
    assert cfg.public and cfg.public_port == 8081
    assert (cfg.access_team, cfg.public_host) == ("beispiel", "flightpanel.example.com")   # klein geschrieben
    for missing in PUBLIC:
        partial = {k: v for k, v in PUBLIC.items() if k != missing}
        with pytest.raises(ValueError, match=f"es fehlt {missing}"):
            Config.from_env({**partial, "DATA_DIR": DATA})
    with pytest.raises(ValueError, match="anderer Port"):
        Config.from_env({**PUBLIC, "PUBLIC_PORT": "8080", "DATA_DIR": DATA})


@pytest.mark.parametrize(("key", "raw"), [("ACCESS_AUD", "abc"), ("ACCESS_AUD", "g" * 64),
                                          ("ACCESS_TEAM", "zwei worte"), ("ACCESS_TEAM", "-x"),
                                          ("PUBLIC_HOST", "localhost"), ("PUBLIC_HOST", "https://x.example.com")])
def test_public_settings_are_checked(key, raw):
    with pytest.raises(ValueError, match=f"{key}="):
        Config.from_env({**PUBLIC, key: raw, "DATA_DIR": DATA})


def test_lan_hosts_are_a_list_of_names():
    cfg = Config.from_env({"LAN_HOSTS": "nas.fritz.box, Laptop", "DATA_DIR": DATA})
    assert cfg.lan_hosts == ("nas.fritz.box", "laptop")
    with pytest.raises(ValueError, match="LAN_HOSTS="):
        Config.from_env({"LAN_HOSTS": "nas/x", "DATA_DIR": DATA})


# ------------------------------------------------------------------------- Flughafen je Panel (Regionen) --
KEMPTEN = {"HOME_LAT": "47.73", "HOME_LON": "10.32"}       # 560 km von BER, 29 km von FMM


def test_a_panel_may_have_its_own_airport():
    server = Config.from_env(env())
    fmm = Config.for_panel(server, {"AIRPORT": "fmm", "RUNWAY": "240", **KEMPTEN})
    assert (fmm.local_airport_iata, fmm.metar_station, fmm.runway_course) == ("FMM", "EDJA", 240)
    assert fmm.curfew_hours is None
    assert abs(fmm.airport_lat - 47.988) < 0.01 and abs(fmm.airport_lon - 10.238) < 0.01 and fmm.airport_alt_m == 633
    assert fmm.has_airport and fmm.metar and fmm.region_key == "FMM"
    assert too_far(server, fmm) is None                                     # gemessen vom eigenen Flughafen
    with pytest.raises(ValueError, match="RUNWAY"):
        Config.for_panel(server, {"AIRPORT": "FMM"})
    with pytest.raises(ValueError, match=r"airports.json"):
        Config.for_panel(server, {"AIRPORT": "XYZ", "RUNWAY": "240"})
    problems: list = []
    kept = Config.for_panel(server, {"AIRPORT": "XYZ", "RUNWAY": "240", "VIEW_FROM": "45"}, problems)
    assert kept.local_airport_iata == "BER" and kept.view_from == 45 and [p[0] for p in problems] == ["AIRPORT"]
    own = Config.for_panel(server, {"RUNWAY": "69", "CURFEW": "23:00-06:00"})     # nur Landerichtung und Nachtruhe
    assert own.local_airport_iata == "BER" and own.runway_course == 69 and own.curfew_hours == (23 * 60, 6 * 60)


def test_a_panel_may_have_no_airport():
    server = Config.from_env(env())
    none = Config.for_panel(server, {"AIRPORT": "-", **KEMPTEN})
    assert not none.has_airport and none.local_airport_iata == "" and none.metar is False and none.metar_station == ""
    assert (none.airport_lat, none.airport_lon) == (47.73, 10.32)
    assert none.runway_course is None and none.curfew_hours is None
    assert too_far(server, none) is None and none.region_key not in ("BER", "")


def test_without_airport_keys_a_panel_is_as_before():
    server = Config.from_env(env())
    same = Config.for_panel(server, {})
    assert replace(same, home_alt_m=server.home_alt_m) == server and same.has_airport and same.region_key == "BER"
    by_env = {f.metadata["env"]: f for f in panel_fields()}
    assert {"AIRPORT", "RUNWAY", "CURFEW"} <= set(by_env)
    assert default_text(by_env["AIRPORT"]) == "" and default_text(by_env["RUNWAY"]) == ""
    assert default_text(by_env["CURFEW"]) == ""
    munich = Config.for_panel(server, {"HOME_LAT": "48.35", "HOME_LON": "11.79"}, remote=True)
    assert "BER" in too_far(server, munich)                                 # ohne eigenen Flughafen wie bisher


def test_evening_starts_at_sunset_unless_day_hours_are_set():
    c = Config.for_panel(make_cfg(), {"BRIGHTNESS_DAY": "90", "BRIGHTNESS_EVENING": "35", "QUIET_HOURS": "00:00-00:00"})

    def at(month, hour):
        return c.brightness(datetime(2026, month, 21, hour, tzinfo=UTC).timestamp())
    assert (at(6, 12), at(6, 19), at(6, 23)) == (90, 90, 35)                   # Sommer: um 19 Uhr UTC noch Tag
    assert (at(12, 12), at(12, 16)) == (90, 35)                                # Winter: am Nachmittag schon Abend
    c = replace(c, day_hours=(0, 24 * 60 - 1))
    assert at(12, 16) == 90


def test_eye_level_is_estimated_from_the_airport_unless_set():
    server = make_cfg()
    assert Config.for_panel(server, {}).home_alt_m == server.airport_alt_m
    assert Config.for_panel(server, {"HOME_ALT_M": "61.5"}).home_alt_m == 61.5
    far = Config.for_panel(server, {"AIRPORT": "-", "HOME_LAT": "48.35", "HOME_LON": "11.79"})
    assert far.home_alt_m > 300                                                # ohne Flughafen: wie der nächste

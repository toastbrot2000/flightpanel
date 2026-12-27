"""Wer fliegt: Betreiber aus dem Callsign, Airline oder nicht, kurze Anzeigenamen,
und ob eine Route aus einer Datenbank zur Position des Flugzeugs passt.

names ist data/airlines.json (data.load_airlines): ICAO-Code -> Name, Logo-Code,
Airline oder nicht."""

from .geo import angle_diff, bearing_deg, haversine_km
from .issues import Issues, names_match
from .model import State

# ADS-B-Kategorien, die nie eine Airline sind: leicht (A1), Hubschrauber (A7),
# Segler, Ballon, Fallschirm, Ultraleicht, Drohne, Raumfahrt (B1-B7)
NON_AIRLINE_CATEGORIES = {"A1", "A7", "B1", "B2", "B3", "B4", "B6", "B7"}
# Groß und schwer (A320/737 aufwärts); Businessjets sind A1/A2
AIRLINER_CATEGORIES = {"A3", "A4", "A5", "A6"}
# Landen nicht auf der Piste: Hubschrauber, Segler, Ballon, Fallschirm, UL, Drohne, Raumfahrt
NOT_RUNWAY_CATEGORIES = {"A7", "B1", "B2", "B3", "B4", "B6", "B7"}

# flying_away: erst ab dieser Höhe und Entfernung von beiden Flughäfen sagt der Kurs etwas über die Strecke
CRUISE_M, AWAY_KM, AWAY_DEG = 5000, 150, 120

# Fällt aus langen Firmennamen weg: "Deutsche Lufthansa AG" -> "Lufthansa"
_LEGAL_WORDS = {"AG", "GMBH", "LTD", "LIMITED", "PLC", "SA", "S.A.", "INC", "LLC", "CO", "COMPANY",
                "AIRLINES", "AIRLINE", "AIRWAYS", "DEUTSCHE", "THE", "GROUP", "EUROPE", "UK"}


def callsign_airline(callsign: str) -> str:
    """ICAO-Betreibercode aus dem Callsign: drei Buchstaben, dann eine Ziffer
    (EZY45KZ, DLH2041). Kennzeichen wie DEABC oder N123AB sind keine Airline."""
    cs = callsign or ""
    if len(cs) >= 4 and cs[:3].isalpha() and cs[3].isdigit():
        return cs[:3]
    return ""


def is_airline(callsign: str, route: dict, names: dict[str, dict], category: str = "",
               military: bool = False) -> bool:
    """Linien-, Charter- und Frachtflüge. Private Flüge haben kein Airline-Callsign
    (DEABC), Rettung, Polizei und Militär stehen in airlines.json mit
    "airline": false (CHX31 = Christoph 31), Hubschrauber und Leichtflugzeuge
    erkennt adsb.lol an der Kategorie. Unbekannte Betreiber zählen, wenn adsbdb
    eine Route mit Airline kennt oder das Flugzeug groß ist (SVI8222, ein
    ägyptischer Charter, A3); BFX1073, ein Businessjet ohne Route, zählt nicht,
    ein unbekannter Betreiber mit einem Militärflugzeug auch nicht."""
    code = callsign_airline(callsign)
    if not code or category in NON_AIRLINE_CATEGORIES:
        return False
    if code in names:
        return names[code]["airline"]
    if military:
        return False
    return bool(route.get("airline_icao")) or category in AIRLINER_CATEGORIES


def unknown_military(callsign: str, military: bool, names: dict[str, dict]) -> bool:
    """Ein Militärflugzeug, dessen Betreiber nicht in airlines.json steht: Dann ist "Militär" das Beste, was sich sagen
    lässt. Sonst sagt der Eintrag mehr (Bundespolizei, easyJet)."""
    return military and (callsign or "")[:3] not in names


SHORT_NAME = 12   # Zeichen, die neben dem Logo in großer Schrift passen


def short_airline(name: str, icao: str, names: dict[str, dict]) -> str:
    """Anzeigename: aus airlines.json, sonst der eingedampfte Firmenname. Zu lang:
    Wörter von hinten weg, nie mitten im Wort ("Copenhagen Airtaxi" -> "Copenhagen");
    ein einzelnes langes Wort bleibt ganz, die Anzeige nimmt dann kleinere Schrift."""
    if icao in names and names[icao]["name"]:
        return names[icao]["name"]
    if not name:
        return ""
    words = [w for w in name.replace(",", " ").split() if w.upper().strip(".") not in _LEGAL_WORDS] or name.split()
    while len(words) > 1 and len(" ".join(words)) > SHORT_NAME:
        words.pop()
    return " ".join(words)


def route_plausible(route: dict, lat: float, lon: float) -> bool:
    """Routendatenbanken kennen Strecken pro Callsign, und Airlines verwenden
    Callsigns für andere Strecken weiter. Liegt das Flugzeug weit neben der
    Strecke (Umweg über seine Position > 20 % + 100 km), ist die Route veraltet.
    Von X nach X sagt nichts darüber, woher es kommt. Ohne Koordinaten (alte
    Cache-Einträge) gilt sie als plausibel."""
    if route.get("origin") and route.get("origin") == route.get("dest"):
        return False
    o, d = route.get("origin_pos"), route.get("dest_pos")
    if not (o and d):
        return True
    direct = haversine_km(o[0], o[1], d[0], d[1])
    via = haversine_km(o[0], o[1], lat, lon) + haversine_km(lat, lon, d[0], d[1])
    return via <= direct * 1.2 + 100


def flying_away(route: dict, s: State) -> bool:
    """Fliegt das Flugzeug vom Ziel seiner Route weg und auf ihren Anfang zu? Dann ist sie der Hinflug oder veraltet,
    auch wenn die Position passt. Ein Umweg um gesperrten Luftraum führt dagegen von beiden weg. Nur unterwegs:
    tief oder in Flughafennähe zeigen Abflug und Anflug in jede Richtung."""
    o, d = route.get("origin_pos"), route.get("dest_pos")
    if not (o and d) or s.on_ground or s.track_deg is None or s.alt_m is None or s.alt_m < CRUISE_M:
        return False
    if min(haversine_km(s.lat, s.lon, *o), haversine_km(s.lat, s.lon, *d)) < AWAY_KM:
        return False
    return (angle_diff(s.track_deg, bearing_deg(s.lat, s.lon, *d)) > AWAY_DEG
            and angle_diff(s.track_deg, bearing_deg(s.lat, s.lon, *o)) < 180 - AWAY_DEG)


def note_operator(issues: Issues, s: State, route: dict, names: dict[str, dict], airline: bool) -> None:
    """Unbekannte Betreiber und Namen, die nicht zu adsbdb passen: Kandidaten fürs
    Nachpflegen von airlines.json (GET /issues)."""
    code = callsign_airline(s.callsign)
    if not code:
        return
    if code not in names:
        issues.note("unknown_operator", code, s.callsign, adsbdb=route.get("airline", ""),
                    category=s.category, type=s.actype, counted_as="airline" if airline else "other")
    elif (route.get("airline") and route.get("airline_icao") == code
          and route["airline"] != names[code].get("adsbdb")       # geprüft, siehe data.load_airlines
          and not names_match(names[code]["name"], route["airline"])):
        issues.note("name_mismatch", code, s.callsign, ours=names[code]["name"], adsbdb=route["airline"])

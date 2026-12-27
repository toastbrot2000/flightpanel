"""server/flightpanel/cities.json erzeugen: IATA-Code -> Stadt, so wie sie hier heißt ("MXP": "Mailand"), für die
zweite Zeile des Panels.

    git clone --depth 1 https://github.com/vradarserver/standing-data
    python3 tools/make_cities.py standing-data

Quelle: die Flughafenliste von Virtual Radar Server (vradarserver/standing-data, gemeinfrei, CC0), nur für Flughäfen
aus data/airports.json. GERMAN geht vor: deutsche Namen, und Orte, unter denen man den Flughafen kennt (Hahn, Malta).
Nur bei Bedarf neu erzeugen; das Ergebnis liegt im Repo, beim Code statt in data/, damit es mit jedem Image kommt."""

import csv
import glob
import json
import os
import re
import sys

DATA = os.path.join(os.path.dirname(__file__), "..", "data")
OUT = os.path.join(os.path.dirname(__file__), "..", "server", "flightpanel", "cities.json")

# Name in der Quelle -> Name auf dem Panel
GERMAN = {
    "Frankfurt-am-Main": "Frankfurt", "Munich": "München", "Cologne": "Köln", "Vienna": "Wien", "Milan": "Mailand",
    "Rome": "Rom", "Roma": "Rom", "Venezia": "Venedig", "Firenze": "Florenz", "Napoli": "Neapel", "Torino": "Turin",
    "Genova": "Genua", "Bolzano": "Bozen", "Nice": "Nizza", "Strasbourg": "Straßburg", "Brussels": "Brüssel",
    "Antwerp": "Antwerpen", "Liège": "Lüttich", "Luxembourg": "Luxemburg", "Copenhagen": "Kopenhagen",
    "Gothenburg": "Göteborg", "Lisbon": "Lissabon", "Sevilla": "Sevilla", "Geneva": "Genf", "Athens": "Athen",
    "Warsaw": "Warschau", "Kraków": "Krakau", "Gdańsk": "Danzig", "Wrocław": "Breslau", "Poznań": "Posen",
    "Katowice": "Kattowitz", "Łódź": "Lodz", "Rzeszów": "Rzeszow", "Prague": "Prag", "Brno": "Brünn",
    "Bucharest": "Bukarest", "Belgrad": "Belgrad", "Moscow": "Moskau", "St. Petersburg": "Petersburg", "Kiev": "Kyjiw",
    "Lviv": "Lwiw", "Chişinău": "Chisinau", "Timişoara": "Temeswar", "Sibiu": "Hermannstadt", "Cluj-Napoca": "Cluj",
    "Iaşi": "Iasi", "Bacău": "Bacau", "Târgu Mureş": "Targu Mures", "Prishtina": "Pristina", "Nis": "Nis",
    "İzmir": "Izmir", "Elazığ": "Elazig", "Şanlıurfa": "Sanliurfa", "Eskişehir": "Eskisehir", "Çorlu": "Corlu",  # noqa: RUF001
    "Thessaloniki": "Thessaloniki", "Kerkyra Island": "Korfu", "Rodes Island": "Rhodos", "Souda": "Chania",
    "Larnarca": "Larnaka", "Nicosia": "Nikosia", "Zakynthos Island": "Zakynthos", "Kefallinia Island": "Kefalonia",
    "Santorini Island": "Santorin", "Luqa": "Malta", "Olbia": "Olbia", "Palma De Mallorca": "Palma",
    "Tenerife Island": "Teneriffa", "Gran Canaria Island": "Gran Canaria", "Menorca Island": "Menorca",
    "Sta Cruz de la Palma, La Palma Island": "La Palma", "Funchal": "Madeira", "Vila Baleira": "Porto Santo",
    "Cairo": "Kairo", "Algiers": "Algier", "Tripoli": "Tripolis", "Marrakech": "Marrakesch", "Tangier": "Tanger",
    "Beirut": "Beirut", "Baghdad": "Bagdad", "Tehran": "Teheran", "Arbil": "Erbil", "Kuwait City": "Kuwait",
    "Riyadh": "Riad", "Jeddah": "Dschidda", "Ad Dammam": "Dammam", "Muscat": "Maskat", "Sharjah": "Schardscha",
    "Jebel Ali": "Dubai", "Ar Rayyan": "Doha", "Yerevan": "Jerewan", "Tbilisi": "Tiflis", "Tashkent": "Taschkent",
    "Damascus": "Damaskus", "Beijing": "Peking", "Hong Kong": "Hongkong", "Singapore": "Singapur",
    "New Delhi": "Delhi", "Bangalore": "Bengaluru", "Kiembi Samaki": "Sansibar", "Cape Town": "Kapstadt",
    "Mexico City": "Mexiko-Stadt", "Havana": "Havanna", "Rio De Janeiro": "Rio",
    "Tocumen": "Panama", "Espargos": "Sal", "Rabil": "Boa Vista", "Diass": "Dakar", "Ulan Bator": "Ulaanbaatar",
    "Saint Helier": "Jersey", "Torp": "Oslo Torp", "Vagar": "Färöer", "Evenes": "Narvik", "Westerland": "Sylt",
    "Klagenfurt am Wörthersee": "Klagenfurt", "Ho Chi Minh City": "Saigon", "Bridgetown": "Barbados",
    "Port Louis": "Mauritius", "Reyes Acozac": "Mexiko-Stadt", "Tokoname": "Nagoya", "Senou": "Bamako",
    "Santiago de Compostela": "Santiago", "Jerez de la Forntera": "Jerez", "Hanoi": "Hanoi", "Seoul": "Seoul",
}
# Hier trägt die Quelle einen anderen Ort oder keinen: IATA -> Name
BY_CODE = {
    "HHN": "Hahn", "BSL": "Basel", "MLH": "Basel", "EAP": "Basel", "NYO": "Skavsta", "BVA": "Beauvais",
    "NUE": "Nürnberg", "SXB": "Straßburg", "EWR": "New York", "RMF": "Marsa Alam", "SPX": "Kairo", "VOL": "Volos",
    "SOB": "Balaton", "SZY": "Olsztyn", "COV": "Adana", "OVD": "Asturien", "SCQ": "Santiago", "SEZ": "Seychellen",
    "MLE": "Malediven", "CRL": "Charleroi", "ACE": "Lanzarote", "FUE": "Fuerteventura", "NOC": "Knock", "KIR": "Kerry",
    "DFW": "Dallas", "KYE": "Tripoli", "MOL": "Molde", "KLR": "Kalmar", "RKE": "Roskilde", "RMU": "Murcia",
    "RZV": "Rize", "ETM": "Eilat", "MDE": "Medellín", "SAL": "San Salvador", "ANU": "Antigua", "RUN": "Réunion",
    "MFM": "Macau", "HET": "Hohhot", "CRK": "Clark", "PQC": "Phu Quoc", "UPG": "Makassar", "YIA": "Yogyakarta",
    "NAG": "Nagpur", "VGA": "Vijayawada", "CNN": "Kannur", "EPR": "Esperance", "LBS": "Labasa",
}


# Dort heißen Orte nach europäischen (Athens in Georgia, Roma in Queensland): kein deutscher Name
NAMESAKES = {"US", "AU", "CA"}
MAX_OFF_DEG = 0.5       # liegt der Platz in der Quelle woanders als in airports.json, meint sie einen anderen


def city(iata: str, place: str, country: str) -> str:
    """Der kurze Name eines Orts: "Biarritz/Anglet/Bayonne" -> "Biarritz", "Kos Island" -> "Kos"."""
    german = {} if country in NAMESAKES else GERMAN
    place = place.strip()
    if iata in BY_CODE:
        return BY_CODE[iata]
    if place in german:
        return german[place]
    place = re.split(r"\s*[/,(]", place)[0].removesuffix(" Island").strip()
    return german.get(place, place)


def main() -> None:
    with open(os.path.join(DATA, "airports.json"), encoding="utf-8") as f:
        ours = {a[0]: (a[2], a[3]) for a in json.load(f)["airports"]}
    cities = {}
    for path in glob.glob(os.path.join(sys.argv[1], "airports", "schema-01", "*", "*.csv")):
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                iata = r["IATA"]
                if iata not in ours or any(abs(float(r[k]) - ours[iata][n]) > MAX_OFF_DEG
                                           for n, k in enumerate(("Latitude", "Longitude"))):
                    continue
                if name := city(iata, r["Location"], r["CountryISO2"]):
                    cities[iata] = name
    cities |= {k: v for k, v in BY_CODE.items() if k in ours}
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"_comment": "IATA -> Stadt auf Deutsch. Quelle: vradarserver/standing-data (CC0), "
                               "erzeugt mit tools/make_cities.py", **dict(sorted(cities.items()))},
                  f, ensure_ascii=False, indent=0)
        f.write("\n")
    print(f"{len(cities)} Städte")


if __name__ == "__main__":
    main()

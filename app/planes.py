"""Plane type codes in plain words."""
NAMES = {
    "A19N": "Airbus A319neo", "A20N": "Airbus A320neo", "A21N": "Airbus A321neo", "A319": "Airbus A319", "A320": "Airbus A320", "A321": "Airbus A321",
    "A332": "Airbus A330-200", "A333": "Airbus A330-300", "A338": "Airbus A330-800", "A339": "Airbus A330-900", "A343": "Airbus A340-300", "A346": "Airbus A340-600",
    "A359": "Airbus A350-900", "A35K": "Airbus A350-1000", "A388": "Airbus A380", "A306": "Airbus A300", "A310": "Airbus A310", "A3ST": "Airbus Beluga", "A337": "Beluga XL",
    "A400": "Airbus A400M", "BCS1": "Airbus A220-100", "BCS3": "Airbus A220-300",
    "B712": "Boeing 717", "B733": "Boeing 737-300", "B734": "Boeing 737-400", "B737": "Boeing 737-700", "B738": "Boeing 737-800", "B739": "Boeing 737-900",
    "B37M": "Boeing 737 MAX 7", "B38M": "Boeing 737 MAX 8", "B39M": "Boeing 737 MAX 9", "B744": "Boeing 747-400", "B748": "Boeing 747-8", "BLCF": "Dreamlifter",
    "B752": "Boeing 757-200", "B753": "Boeing 757-300", "B762": "Boeing 767-200", "B763": "Boeing 767-300", "B764": "Boeing 767-400",
    "B772": "Boeing 777-200", "B77L": "Boeing 777-200LR", "B773": "Boeing 777-300", "B77W": "Boeing 777-300ER", "B779": "Boeing 777-9",
    "B788": "Boeing 787-8", "B789": "Boeing 787-9", "B78X": "Boeing 787-10", "MD11": "MD-11", "MD82": "MD-82", "MD83": "MD-83", "MD88": "MD-88",
    "CRJ2": "CRJ-200", "CRJ7": "CRJ-700", "CRJ9": "CRJ-900", "CRJX": "CRJ-1000", "E135": "Embraer 135", "E145": "Embraer 145", "E45X": "Embraer 145XR",
    "E170": "Embraer 170", "E75L": "Embraer 175", "E75S": "Embraer 175", "E190": "Embraer 190", "E195": "Embraer 195", "E290": "Embraer E190-E2", "E295": "Embraer E195-E2",
    "AT43": "ATR 42", "AT45": "ATR 42", "AT46": "ATR 42", "AT72": "ATR 72", "AT75": "ATR 72", "AT76": "ATR 72", "DH8A": "Dash 8-100", "DH8C": "Dash 8-300", "DH8D": "Dash 8-400",
    "SF34": "Saab 340", "C208": "Cessna Caravan", "C402": "Cessna 402", "P212": "Tecnam P2012",
    "C150": "Cessna 150", "C152": "Cessna 152", "C172": "Cessna 172", "C182": "Cessna 182", "C82R": "Cessna 182", "C206": "Cessna 206", "C210": "Cessna 210", "C185": "Cessna 185", "C180": "Cessna 180",
    "P28A": "Piper Cherokee", "P28R": "Piper Arrow", "PA32": "Piper Cherokee Six", "P32R": "Piper Saratoga", "PA34": "Piper Seneca", "PA44": "Piper Seminole", "PA46": "Piper Malibu", "PA18": "Piper Super Cub", "J3": "Piper Cub",
    "SR20": "Cirrus SR20", "SR22": "Cirrus SR22", "S22T": "Cirrus SR22T", "SF50": "Cirrus Vision Jet", "DA40": "Diamond DA40", "DA42": "Diamond DA42", "DA62": "Diamond DA62",
    "BE33": "Beech Bonanza", "BE35": "Beech Bonanza", "BE36": "Beech Bonanza", "BE58": "Beech Baron", "BE9L": "King Air 90", "BE20": "King Air 200", "B350": "King Air 350", "M20P": "Mooney M20", "M20T": "Mooney M20",
    "PC12": "Pilatus PC-12", "PC24": "Pilatus PC-24", "TBM7": "TBM 700", "TBM8": "TBM 850", "TBM9": "TBM 900",
    "C25A": "Citation CJ2", "C25B": "Citation CJ3", "C25C": "Citation CJ4", "C510": "Citation Mustang", "C525": "Citation Jet", "C550": "Citation II", "C560": "Citation V", "C56X": "Citation Excel", "C680": "Citation Sovereign", "C68A": "Citation Latitude", "C700": "Citation Longitude", "C750": "Citation X",
    "CL30": "Challenger 300", "CL35": "Challenger 350", "CL60": "Challenger 600", "GL5T": "Global 5000", "GLEX": "Global Express", "GL7T": "Global 7500", "E50P": "Phenom 100", "E55P": "Phenom 300", "E545": "Praetor 500", "E550": "Praetor 600",
    "F2TH": "Falcon 2000", "F900": "Falcon 900", "FA7X": "Falcon 7X", "FA8X": "Falcon 8X", "GLF4": "Gulfstream IV", "GLF5": "Gulfstream V", "GLF6": "Gulfstream G650", "GA5C": "Gulfstream G500", "GA6C": "Gulfstream G600", "GA7C": "Gulfstream G700", "GA8C": "Gulfstream G800", "G280": "Gulfstream G280",
    "LJ35": "Learjet 35", "LJ45": "Learjet 45", "LJ60": "Learjet 60", "LJ75": "Learjet 75", "H25B": "Hawker 800", "BE40": "Beechjet 400", "HDJT": "HondaJet",
    "K35R": "KC-135 Stratotanker", "K35E": "KC-135 Stratotanker", "KC46": "KC-46 Pegasus", "C17": "C-17 Globemaster", "C5M": "C-5 Galaxy", "C130": "C-130 Hercules", "C30J": "C-130J Hercules", "P8": "P-8 Poseidon", "P3": "P-3 Orion", "E3TF": "E-3 Sentry", "E6": "E-6 Mercury",
    "B52": "B-52 Stratofortress", "B1": "B-1 Lancer", "B2": "B-2 Spirit", "F15": "F-15 Eagle", "F16": "F-16 Falcon", "F18S": "F-18 Super Hornet", "F35": "F-35 Lightning", "F22": "F-22 Raptor", "A10": "A-10 Warthog", "U2": "U-2 Dragon Lady", "V22": "V-22 Osprey", "T38": "T-38 Talon", "TEX2": "T-6 Texan II",
    "H60": "Black Hawk", "H47": "Chinook", "H64": "Apache", "R22": "Robinson R22", "R44": "Robinson R44", "R66": "Robinson R66", "EC35": "Airbus H135 heli", "EC45": "Airbus H145 heli", "EC30": "Airbus H130 heli", "AS50": "Airbus H125 heli", "A139": "AW139 heli", "A109": "AW109 heli", "B06": "Bell JetRanger", "B407": "Bell 407", "B429": "Bell 429", "S76": "Sikorsky S-76",
    "CONC": "Concorde", "DC3": "Douglas DC-3", "B17": "B-17 Flying Fortress", "B25": "B-25 Mitchell", "P51": "P-51 Mustang", "GLID": "Glider", "BALL": "Balloon", "SHIP": "Airship",
}
SPECIAL = {"A388", "A3ST", "A337", "A400", "BLCF", "B744", "B748", "A343", "A346", "MD11", "CONC", "DC3", "B17", "B25", "P51", "B52", "B1", "B2", "U2", "SHIP", "BALL", "F15", "F16", "F18S", "F35", "F22", "A10", "V22", "C5M", "C17"}


def name(code, fallback=None):
    return NAMES.get(code or "") or fallback or (code or None)

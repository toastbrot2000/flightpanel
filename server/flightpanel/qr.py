"""QR-Code für das Panel (setup_frame): genau so viel, wie auf 32 Zeilen passt. Version 3 (29 x 29 Module, ein
Pixel je Modul), Byte-Modus, Fehlerkorrektur M, für längere Texte L (ISO/IEC 18004). Beide haben einen einzigen
Block, das Verschränken der größeren Codes entfällt. Den Code zum Einrichtungs-WLAN zeichnet die Firmware selbst."""

from PIL import Image

from .colors import ARR_C, NAME
from .draw import ROW1, ROW2, ROW3, center
from .fonts import FONT_MID

SIZE = 29
LIT = (160, 160, 160)                   # helles Feld, gedimmt wie in der Firmware (QR_WHITE)
BOX_W = SIZE + 4                        # links und rechts je zwei Module Ruhezone; oben und unten bleibt 1 bis 2
DATA = {"M": 44, "L": 55}               # Datenwörter von Version 3 mit einem Block; die übrigen von 70 korrigieren
TOTAL = 70
FORMAT = {"L": 1, "M": 0}
MASKS = (lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
         lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
         lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
         lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0)

Matrix = list[list[bool]]               # [y][x], True = dunkel


def _mul(a: int, b: int) -> int:
    """Produkt in GF(256) mit dem Polynom 0x11D."""
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = a << 1 ^ (0x11D if a & 0x80 else 0)
        b >>= 1
    return r


def _ecc(data: list[int], n: int) -> list[int]:
    """Die n Korrekturwörter (Reed-Solomon): der Rest der Division durch das Generatorpolynom."""
    gen, root = [1], 1
    for _ in range(n):
        gen = [a ^ _mul(b, root) for a, b in zip([*gen, 0], [0, *gen], strict=True)]
        root = _mul(root, 2)
    rest = [0] * n
    for d in data:
        factor = d ^ rest[0]
        rest = [a ^ _mul(g, factor) for a, g in zip([*rest[1:], 0], gen[1:], strict=True)]
    return rest


def _codewords(raw: bytes, level: str) -> list[int]:
    size = DATA[level]
    bits = f"0100{len(raw):08b}" + "".join(f"{b:08b}" for b in raw)
    bits += "0000"                      # Ende; Modus, Länge und Ende füllen zusammen genau zwei Byte
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    data += [(0xEC, 0x11)[i % 2] for i in range(size - len(data))]
    return data + _ecc(data, TOTAL - size)


def _fixed() -> dict[tuple[int, int], bool]:
    """Suchmuster mit Rand, Taktlinien, Ausrichtungsmuster und das eine immer dunkle Modul: {(x, y): dunkel}."""
    m = {(i, 6): i % 2 == 0 for i in range(SIZE)} | {(6, i): i % 2 == 0 for i in range(SIZE)}
    for cx, cy, r in ((3, 3, 4), (SIZE - 4, 3, 4), (3, SIZE - 4, 4), (SIZE - 7, SIZE - 7, 2)):
        for y in range(cy - r, cy + r + 1):
            for x in range(cx - r, cx + r + 1):
                if 0 <= x < SIZE and 0 <= y < SIZE:
                    d = max(abs(x - cx), abs(y - cy))
                    m[x, y] = d not in (2, 4) if r == 4 else d != 1
    m[8, SIZE - 8] = True
    return m


def _format(level: str, mask: int) -> dict[tuple[int, int], bool]:
    """Stufe und Maske, zweimal, mit ihrer eigenen Fehlerkorrektur (BCH 15,5)."""
    v = FORMAT[level] << 3 | mask
    rest = v
    for _ in range(10):
        rest = rest << 1 ^ (0x537 if rest >> 9 else 0)
    bits = (v << 10 | rest) ^ 0x5412
    line = [0, 1, 2, 3, 4, 5, 7, 8]
    first = [(8, y) for y in line] + [(x, 8) for x in reversed(line[:-1])]
    second = [(SIZE - 1 - i, 8) for i in range(8)] + [(8, SIZE - 7 + i) for i in range(7)]
    return {at: bool(bits >> i & 1) for places in (first, second) for i, at in enumerate(places)}


def _path(taken) -> list[tuple[int, int]]:
    """Die freien Module in der Reihenfolge der Daten: Doppelspalten von rechts, abwechselnd auf und ab."""
    out, up = [], True
    for right in [*range(SIZE - 1, 6, -2), 5, 3, 1]:
        for y in reversed(range(SIZE)) if up else range(SIZE):
            out += [(x, y) for x in (right, right - 1) if (x, y) not in taken]
        up = not up
    return out


def _penalty(m: Matrix) -> int:
    """Wie schlecht lesbar (Regeln 1 bis 4 der Norm): lange Läufe, Blöcke, falsche Suchmuster, Schieflage."""
    score = 0
    for rows in (m, [list(c) for c in zip(*m, strict=True)]):
        for row in rows:
            s = "".join("1" if d else "0" for d in row)
            run = 1
            for a, b in zip(s, s[1:] + "x", strict=True):
                if a == b:
                    run += 1
                    continue
                score += run - 2 if run >= 5 else 0
                run = 1
            score += 40 * sum(s.startswith(p, i) for i in range(SIZE) for p in ("10111010000", "00001011101"))
    score += 3 * sum(m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]
                     for y in range(SIZE - 1) for x in range(SIZE - 1))
    dark = sum(map(sum, m))
    return score + 10 * int(abs(dark * 20 - SIZE * SIZE * 10) / (SIZE * SIZE))


def encode(text: str) -> Matrix | None:
    """Der Code zu text, oder None, wenn er nicht in Version 3 passt (höchstens 53 Byte)."""
    raw = text.encode("utf-8")
    level = next((lv for lv in ("M", "L") if len(raw) <= DATA[lv] - 2), None)
    if level is None:
        return None
    bits = "".join(f"{w:08b}" for w in _codewords(raw, level))
    fixed = _fixed()
    path = _path(fixed | _format(level, 0))
    codes = []
    for i, mask in enumerate(MASKS):
        on = fixed | _format(level, i)
        for n, (x, y) in enumerate(path):
            on[x, y] = (n < len(bits) and bits[n] == "1") != mask(x, y)
        codes.append([[on[x, y] for x in range(SIZE)] for y in range(SIZE)])
    return min(codes, key=_penalty)


def setup_frame(url: str, width: int, height: int) -> Image.Image:
    """Nach dem WLAN: links der Code zur Einstellungsseite, rechts, was zu tun ist. Sieht aus wie das Bild zum
    Einrichtungs-WLAN, das die Firmware zeichnet. Passt die Adresse nicht in den Code, nur der Text."""
    img = Image.new("RGB", (width, height), (0, 0, 0))
    code, x0 = encode(url), 0
    if code is not None:
        x0, top = BOX_W, (height - SIZE) // 2
        img.paste(LIT, (0, 0, BOX_W, height))
        for y, row in enumerate(code):
            for x, dark in enumerate(row):
                if dark:
                    img.putpixel((2 + x, top + y), (0, 0, 0))
    for y, s, c in ((ROW1, "Fast fertig", ARR_C), (ROW2, "Code scannen", NAME), (ROW3, "und einrichten", NAME)):
        center(img, FONT_MID, y, s, c, 1.0, x0=x0 + 1)
    return img

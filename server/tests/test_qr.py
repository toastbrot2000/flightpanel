"""Der QR-Code zur Einrichtung (qr.py). Der Vergleichswert stammt vom Dezember 2026: 62 Texte von 27 bis 53 Zeichen
stimmten Modul für Modul mit segno 1.6.6 überein (bis auf dessen zusätzliches Nullbyte vor den Füllwörtern), und
zxing las alle."""

import hashlib

from flightpanel import qr
from flightpanel.fonts import FONT_MID

URL = "https://flightpanel.example.com/settings"


def test_the_code_is_the_one_a_scanner_read():
    code = qr.encode(URL)
    assert len(code) == 29 and all(len(row) == 29 for row in code)
    assert hashlib.sha256("".join("01"[d] for row in code for d in row).encode()).hexdigest()[:16] == "064d73e268041b5f"


def test_reed_solomon_divides_without_remainder():
    """Daten samt Korrekturwörtern sind durch das Generatorpolynom teilbar: Der Rest ist null."""
    for level, size in qr.DATA.items():
        words = qr._codewords(URL.encode(), level)
        assert len(words) == qr.TOTAL and qr._ecc(words, qr.TOTAL - size) == [0] * (qr.TOTAL - size)


def test_what_does_not_fit_has_no_code_but_still_a_picture():
    assert qr.encode("x" * 53) is not None and qr.encode("x" * 54) is None
    img = qr.setup_frame("https://" + "x" * 60, 128, 32)
    assert img.size == (128, 32) and img.getbbox() is not None


def test_the_code_sits_in_a_light_field_beside_the_text():
    img = qr.setup_frame(URL, 128, 32)
    edge = [(x, y) for x in range(qr.BOX_W) for y in range(32) if x < 2 or x >= 31 or y < 1 or y >= 30]
    assert all(img.getpixel(p) == qr.LIT for p in edge)
    assert max(FONT_MID.text_width(s) for s in ("Fast fertig", "Code scannen", "und einrichten")) <= 128 - qr.BOX_W - 1

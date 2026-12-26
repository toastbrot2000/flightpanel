"""Wo die Sonne steht: rein gerechnet (Näherung nach dem Astronomical Almanac, ~0,01°), kein Netz. Für die Karten
und Überflüge (astro.py) und dafür, wann am Panel Abend ist (config.py)."""

import math

SUN_HORIZON = -0.833          # Sonnenauf- und -untergang (Refraktion + Radius)


def _jd(t: float) -> float:
    return t / 86400.0 + 2440587.5


def gmst_rad(t: float) -> float:
    d = _jd(t) - 2451545.0
    return math.radians((280.46061837 + 360.98564736629 * d) % 360)


def sun_radec(t: float) -> tuple[float, float]:
    """Rektaszension und Deklination der Sonne in Radiant."""
    d = _jd(t) - 2451545.0
    g = math.radians((357.529 + 0.98560028 * d) % 360)
    q = (280.459 + 0.98564736 * d) % 360
    lam = math.radians(q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.00000036 * d)
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    dec = math.asin(math.sin(eps) * math.sin(lam))
    return ra, dec


def sun_position(t: float, lat: float, lon: float) -> tuple[float, float]:
    """(Richtung, Höhenwinkel) der Sonne in Grad."""
    ra, dec = sun_radec(t)
    h = gmst_rad(t) + math.radians(lon) - ra
    phi = math.radians(lat)
    elev = math.asin(math.sin(phi) * math.sin(dec) + math.cos(phi) * math.cos(dec) * math.cos(h))
    az = math.atan2(-math.sin(h), math.tan(dec) * math.cos(phi) - math.sin(phi) * math.cos(h))
    return math.degrees(az) % 360, math.degrees(elev)

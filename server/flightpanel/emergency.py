"""Notfall-Squawks erst glauben, wenn zwei Abrufe nacheinander sie melden, und erst vergessen, wenn zwei Abrufe
nacheinander einen normalen Squawk melden.

Ein verstümmelter Empfang oder ein Pilot, der beim Drehen am Transponder kurz über 7700 kommt, legte sonst für einen
Abruf das ganze Panel in Rot. Ein echter Notfall steht minutenlang, er erscheint also einen Abruf später (20 s). Die
Idee stammt aus Glideslope von Sam Houghton (github.com/SamHoughton/Glideslope)."""

from dataclasses import dataclass, replace

from .build import EMERGENCY
from .model import State

KEEP_S = 15 * 60        # so lange zählt eine Meldung mindestens


@dataclass
class _Report:
    code: str
    first: float                # Abruf der ersten Meldung
    last: float                 # der letzten
    believed: bool = False
    normal: float | None = None # erster Abruf mit normalem Squawk danach


class Squawks:
    def __init__(self):
        self._seen: dict[str, _Report] = {}     # icao24 -> Meldung

    def confirmed(self, states: list[State], now: float, period_s: float = 0) -> list[State]:
        """Dieselben Flugzeuge, die Notfall-Squawks so, wie sie gelten: noch unbestätigte fehlen, bestätigte überstehen
        einen einzelnen anderen Squawk. now: Beginn des Abrufs, für alle Regionen derselbe; sehen zwei Regionen ein
        Flugzeug, zählt das nur einmal. period_s: Abstand der Abrufe, bei OpenSky ohne Konto viele Minuten."""
        keep = max(KEEP_S, 3 * period_s)
        self._seen = {k: v for k, v in self._seen.items() if now - v.last <= keep}
        return [replace(s, squawk=code) if (code := self._believe(s, now)) != s.squawk else s for s in states]

    def _believe(self, s: State, now: float) -> str:
        r = self._seen.get(s.icao24)
        if s.squawk in EMERGENCY:
            if r is None or (r.code != s.squawk and not r.believed):
                r = self._seen[s.icao24] = _Report(s.squawk, now, now)
            r.code, r.last, r.normal = s.squawk, now, None      # bestätigt gilt auch ein Wechsel (7600 auf 7700)
            r.believed = r.believed or r.first < now
            return s.squawk if r.believed else ""
        if r is None or not s.squawk:                           # ohne Angabe: die Meldung bleibt stehen
            return s.squawk
        if r.believed and (r.normal is None or r.normal == now):
            r.normal = now
            return r.code
        del self._seen[s.icao24]
        return s.squawk

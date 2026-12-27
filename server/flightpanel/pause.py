"""Pause für eine Quelle, die nicht antwortet. Ohne sie wartete jedes Flugzeug nacheinander die volle Zeit ab, bei jedem
Abruf neu, und die Positionen kämen Minuten zu spät (adsbdb.py, origins.py).

Scheitert eine Frage (Zeitüberschreitung, Serverfehler), wird sie fünf Minuten lang nicht wiederholt: Ein Callsign, an
dem die Quelle hängt, hält so die anderen nicht auf. Scheitern drei verschiedene ohne Erfolg dazwischen, fragt eine
Minute lang niemand; danach genügt ein weiterer Fehler, und die Pause verdoppelt sich, bis höchstens zehn Minuten."""

import time

MIN_S, MAX_S = 60, 600
SKIP_S = 5 * 60
FAILURES = 3


class Pause:
    def __init__(self):
        self.until = 0.0
        self._last = 0
        self._failures = 0
        self._skip: dict[str, float] = {}

    def active(self, question: str = "") -> bool:
        now = time.time()
        return now < self.until or now < self._skip.get(question, 0)

    def failed(self, question: str) -> None:
        now = time.time()
        self._skip = {q: t for q, t in self._skip.items() if t > now} | {question: now + SKIP_S}
        self._failures += 1
        if self._failures >= FAILURES:
            self.rest()

    def rest(self, wait_s: float = 0) -> None:
        """Pause für alle. wait_s: so lange will die Quelle selbst Ruhe (429)."""
        self._last = min(MAX_S, max(MIN_S, self._last * 2))
        self.until = time.time() + max(self._last, wait_s)

    def worked(self) -> None:
        self.until, self._last, self._failures = 0.0, 0, 0

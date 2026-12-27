"""Pause für eine Quelle, die nicht antwortet. Ohne sie wartete jedes Flugzeug nacheinander die volle Zeit ab, bei jedem
Abruf neu, und die Positionen kämen Minuten zu spät (adsbdb.py, origins.py). Nach einem Ausfall fragt eine Minute lang
niemand, bei Wiederholung doppelt so lang, höchstens zehn Minuten. Ein Serverfehler (5xx) zählt erst, wenn er bei zwei
verschiedenen Fragen nacheinander kommt: Ein Callsign, an dem die Quelle scheitert, hält die anderen nicht auf."""

import time

MIN_S, MAX_S = 60, 600


class Pause:
    def __init__(self):
        self.until = 0.0
        self._last = 0
        self._suspect = ""

    def active(self) -> bool:
        return time.time() < self.until

    def failed(self, wait_s: float = 0) -> None:
        """wait_s: so lange will die Quelle selbst Ruhe (429)."""
        self._last = min(MAX_S, max(MIN_S, self._last * 2))
        self.until = time.time() + max(self._last, wait_s)

    def server_error(self, what: str) -> None:
        if self._suspect and self._suspect != what:
            self.failed()
        self._suspect = what

    def worked(self) -> None:
        self.until, self._last, self._suspect = 0.0, 0, ""

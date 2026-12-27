"""Was an einem Flughafen über Abrufe hinweg gilt, für alle Panels mit diesem Flughafen gleich. main.App hält eines
je Flughafen (airfield_for) und rechnet jeden Abruf einmal ein (observe): Landefolge, Abflüge und Landerichtung
hängen nur vom Flughafen ab, nicht vom Fenster.

  recent          wer in den letzten Minuten hier landete oder startete (airport.Recent), für build_model
  landing_course  Landerichtung des letzten Abrufs, Startwert für den nächsten (build_model prev_course)
  course          bestätigte Landerichtung für die Pistenkarten (cards/runway.py): Ein Wechsel gilt erst nach
                  COURSE_CONFIRM Abrufen in Folge. Dazu die vorige, seit wann sie gilt (course_since) und wann
                  Verkehr sie zuletzt bestätigt hat (course_seen). Liegt in der Datenbank (state "course:<IATA>";
                  aus der Zeit mit einem Flughafen für alle "course", einmalig übernommen) und übersteht Neustarts;
                  nach einem Neustart ist sie auch der erste Startwert.
  go_around       wer zuletzt durchgestartet ist (Karte "goaround"): kurz vor der Bahn im Sinkflug, wenig später
                  deutlich höher und im Steigen. Die Idee stammt aus Glideslope (github.com/SamHoughton/Glideslope).
  last_move       letzter Start oder letzte Landung am Platz (idle.Ctx.quiet: erst danach Spielereien)"""

import logging
import time
from collections.abc import Iterable

from .airport import Recent
from .db import Db
from .geo import angle_diff
from .model import DisplayModel, State
from .storage import is_number

log = logging.getLogger("airfield")

COURSE_CONFIRM = 3      # so viele Abrufe in Folge, bis eine neue Landerichtung gilt
FINAL_S = 75            # Landezeit darunter und im Sinkflug: im Endanflug
FINAL_M = 600           # ... und so tief über dem Platz, sonst überquert er ihn nur
CLIMB_WITHIN_S = 150    # so lange danach zählt ein Steigflug als Durchstarten
CLIMB_M, CLIMB_MS = 150, 3.0        # ... um so viel über den tiefsten Punkt, mit so viel Steigen
LANDED_S = 90           # Landezeit darunter zählt als Bewegung am Platz


def _usable(c) -> bool:
    """Eine Landerichtung, wie save() sie schreibt und alte stats.json-Dateien sie hatten; von Hand verändert (Text
    statt Zahl) nicht: Sie hielte sonst die Pistenkarten an."""
    return (isinstance(c, dict) and all(c.get(k) is None or is_number(c[k]) for k in ("now", "prev"))
            and all(is_number(c.get(k, 0)) for k in ("since", "seen")))


class Airfield:
    def __init__(self, db: Db, iata: str = "", legacy: bool = False):
        """iata: der Flughafen, Schlüssel course:<IATA> in der Datenbank (ohne: "course", wie früher). legacy: fehlt
        der eigene Schlüssel, den alten "course" einmalig übernehmen; das gilt für den Flughafen des Servers."""
        self.db = db
        self.key = f"course:{iata}" if iata else "course"
        self.recent = Recent()
        self.last_move = 0.0
        self.go_around: dict | None = None      # {"icao24", "callsign", "airline", "at"}
        self._final: dict[str, tuple[float, float, dict]] = {}      # icao24 -> (tiefste Höhe, wann, Landender)
        self.course: float | None = None
        self.prev_course: float | None = None
        self.course_since = 0.0
        self.course_seen = 0.0
        self._pending: tuple[float, int] | None = None
        self.dirty = False
        c = db.state_get(self.key)
        if c is None and legacy and self.key != "course":
            c = db.state_get("course")
            self.dirty = c is not None          # beim nächsten Speichern unter dem eigenen Schlüssel
        if c is not None and not _usable(c):
            log.warning("Gespeicherte Landerichtung unbrauchbar (%s), beginne ohne", c)
        elif c is not None:
            self.course, self.prev_course = c.get("now"), c.get("prev")
            self.course_since, self.course_seen = c.get("since", 0.0), c.get("seen", 0.0)
        self.landing_course = self.course

    def load_legacy(self, raw: dict) -> None:
        """Die Landerichtung einer alten stats.json übernehmen (main.absorb_legacy, einmalig, nach
        Stats.load_legacy). Von Hand verändert (Text statt Zahl) bleibt sie weg, mit einer Warnung."""
        c = raw.get("course")
        if c is None:
            return
        if not _usable(c):
            log.warning("stats.json: Landerichtung unbrauchbar, übergangen")
            return
        self.course, self.prev_course = c.get("now", self.course), c.get("prev", self.prev_course)
        self.course_since = c.get("since", self.course_since)
        self.course_seen = c.get("seen", self.course_seen)
        self.landing_course = self.course
        self.dirty = True

    def observe(self, model: DisplayModel, now: float, states: Iterable[State] = (),
                field_alt_m: float = 0.0) -> None:
        """Einen Abruf einrechnen, einmal je Abruf; aus welchem Panel das Modell kommt, ist gleich. states: alle
        Flugzeuge des Abrufs, field_alt_m die Höhe des Flughafens."""
        self._go_arounds(model, now, states, field_alt_m)
        arrivals, departures, again = model.arrivals, model.departures, self.go_around
        if again and now - again["at"] < Recent.KEEP_S:         # steigt, startet aber nicht: landet weiter hier
            departures = [d for d in departures if d["icao24"] != again["icao24"]]
            if again["at"] == now:
                arrivals = [*arrivals, again]
        self.recent.update(arrivals, departures, model.generated_at)
        self.landing_course = model.landing_course
        if model.departures or any(a["eta_s"] <= LANDED_S for a in model.arrivals):
            self.last_move = now
        self._course(model, now)

    def _go_arounds(self, model: DisplayModel, now: float, states: Iterable[State], field_alt_m: float) -> None:
        landing = {a["icao24"]: a for a in model.arrivals if a["eta_s"] <= FINAL_S}
        self._final = {k: v for k, v in self._final.items() if now - v[1] <= CLIMB_WITHIN_S}
        for s in states:
            if s.on_ground or s.alt_m is None:
                self._final.pop(s.icao24, None)
                continue
            vrate, seen = s.vrate_ms or 0.0, self._final.get(s.icao24)
            if seen and vrate >= CLIMB_MS and s.alt_m >= seen[0] + CLIMB_M:
                del self._final[s.icao24]
                a = seen[2]
                self.go_around = {"icao24": s.icao24, "callsign": a["callsign"], "airline": a["airline"], "at": now}
                log.info("Durchgestartet: %s", a["callsign"])
            elif (s.icao24 in landing and s.alt_m - field_alt_m < FINAL_M and vrate < -1.0
                  and (seen is None or s.alt_m <= seen[0])):
                self._final[s.icao24] = (s.alt_m, now, landing[s.icao24])

    def _course(self, model: DisplayModel, now: float) -> None:
        c = model.landing_course
        if c is None or not model.course_votes:
            return
        self.course_seen = now
        self.dirty = True
        if self.course is None:
            self.course, self.course_since = c, now
            return
        if angle_diff(c, self.course) < 90:
            self._pending = None
            return
        n = self._pending[1] + 1 if self._pending and angle_diff(self._pending[0], c) < 90 else 1
        self._pending = (c, n)
        if n >= COURSE_CONFIRM:
            self.prev_course, self.course, self.course_since = self.course, c, now
            self._pending = None
            log.info("Landerichtung gewechselt: %03.0f°", c)

    def save(self) -> None:
        """Die bestätigte Landerichtung schreiben (main.App.save(), in einer Transaktion mit den anderen Speichern).
        Als gespeichert gilt sie erst nach dem COMMIT (Db.after_commit); scheitert die Transaktion, schreibt der
        nächste Lauf sie noch einmal. Zwischen save() und COMMIT kommt kein observe() dazwischen (App.save() ist
        synchron)."""
        if not self.dirty:
            return
        self.db.state_set(self.key, {"now": self.course, "prev": self.prev_course, "since": self.course_since,
                                     "seen": self.course_seen})
        self.db.after_commit(self._saved)

    def _saved(self) -> None:
        self.dirty = False

    def report(self) -> dict:
        """Für GET /stats ("course"): jetzige und vorige Landerichtung, seit wann."""
        return {"now": self.course, "prev": self.prev_course,
                "since": time.strftime("%Y-%m-%d %H:%M", time.localtime(self.course_since))
                if self.course_since else None}

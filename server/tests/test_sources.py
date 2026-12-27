"""Flugdaten von adsb.lol: ein hängender Server kostet keinen Abruf, ein Rate-Limit
wird nicht überrannt."""

import asyncio
import json
import re
import time

import aiohttp
import pytest
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

from conftest import DATA, make_db
from flightpanel.adsbdb import AdsbDb
from flightpanel.adsblol import AdsbFi, AdsbLol, retry_after
from flightpanel.cache import Cache
from flightpanel.data import load_airports
from flightpanel.issues import Issues, error_text, without_urls
from flightpanel.opensky import OpenSky
from flightpanel.origins import Origins
from flightpanel.pause import Pause

AC = {"hex": "3c6444", "flight": "DLH4T   ", "lat": 52.4, "lon": 13.6, "alt_baro": 3000, "gs": 200, "track": 250}


class Response:
    def __init__(self, status, body=None, headers=None):
        self.status, self.body, self.headers = status, body, headers or {}

    def raise_for_status(self):
        pass

    async def json(self, content_type=None):
        return self.body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class Session:
    """Antwortet der Reihe nach; eine Exception wird geworfen. Merkt sich die Timeouts."""

    def __init__(self, *answers):
        self.answers, self.timeouts = list(answers), []

    def get(self, url, params=None, headers=None, timeout=None):       # adsb.lol: nur url, OpenSky auch Box und Header
        self.timeouts.append(timeout.total)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_a_hanging_adsblol_server_gets_a_second_try():
    """adsb.lol hat mehrere Server unter einem Namen; im Oktober 2026 brauchte einer
    davon 5 bis 17 s, die anderen 0,1 s. Nach kurzem Warten ein zweiter Versuch,
    den aiohttp an die nächste Adresse schickt, also an einen anderen Server."""
    session = Session(TimeoutError(), Response(200, {"ac": [AC]}))
    lol = AdsbLol(session)
    states = asyncio.run(lol.fetch(52.4, 13.6, 80))
    assert [s.callsign for s in states] == ["DLH4T"] and lol.last_error is None
    assert len(session.timeouts) == 2 and session.timeouts[0] < 10


def test_military_flag():
    from flightpanel.adsblol import parse

    flags = [None, 0, 1, 3, 8, "1"]
    assert [parse({**AC, "dbFlags": f}).military for f in flags] == [False, False, True, True, False, False]


def test_adsblol_gives_up_after_the_second_try():
    session = Session(TimeoutError(), TimeoutError())
    lol = AdsbLol(session)
    with pytest.raises(TimeoutError):
        asyncio.run(lol.fetch(52.4, 13.6, 80))
    assert lol.last_error == "TimeoutError" and len(session.timeouts) == 2


def test_adsblol_rate_limit_is_not_retried():
    session = Session(Response(429))
    lol = AdsbLol(session)
    with pytest.raises(RuntimeError, match="429"):
        asyncio.run(lol.fetch(52.4, 13.6, 80))
    assert len(session.timeouts) == 1 and lol.backoff_until > 0


def test_adsblol_waits_as_long_as_the_server_asks():
    """429 mit Retry-After: so lange Pause, höchstens eine Stunde; kürzer als die eigene Pause zählt nicht."""
    for header, pause in (("1800", 1800), ("50000", 3600), ("5", 60), ("bald", 60)):
        lol = AdsbLol(Session(Response(429, headers={"Retry-After": header})))
        before = time.time()
        with pytest.raises(RuntimeError, match=f"Pause {pause} s"):
            asyncio.run(lol.fetch(52.4, 13.6, 80))
        assert 0 <= lol.backoff_until - before - pause < 5
    assert retry_after(None) == 0 and retry_after("-5") == 0


def test_only_adsblol_gets_the_key():
    sent = []

    class Keys(Session):
        def get(self, url, headers=None, **kw):
            sent.append((headers, kw.pop("allow_redirects", True)))
            return super().get(url, **kw)

    for source in (AdsbLol(Keys(Response(200, {"ac": []})), "geheim"), AdsbLol(Keys(Response(200, {"ac": []}))),
                   AdsbFi(Keys(Response(200, {"ac": []})))):
        asyncio.run(source.fetch(52.4, 13.6, 80))
    # mit Schlüssel keine Umleitung: aiohttp schickte ihn sonst an den fremden Server mit
    assert sent == [({"x-api-key": "geheim"}, False), (None, True), (None, True)]
    with pytest.raises(RuntimeError, match="HTTP 302"):
        asyncio.run(AdsbLol(Keys(Response(302)), "geheim").fetch(52.4, 13.6, 80))


def test_a_silent_source_gets_a_break(tmp_path):
    """adsbdb und die Flugspur antworten nicht: Drei Fragen warten vergeblich, danach fragt eine Weile niemand."""
    cache = Cache(make_db(tmp_path))
    session = Session(TimeoutError(), TimeoutError(), TimeoutError(),
                      Response(200, {"response": {"aircraft": {"icao_type": "A320"}}}))
    db = AdsbDb(session, "https://adsbdb", cache)
    for callsign in ("DLH1", "DLH1", "DLH2", "DLH3", "DLH4"):
        assert asyncio.run(db.route(callsign)) == {}
    assert len(session.timeouts) == 3
    db.pause.until = 0
    assert asyncio.run(db.aircraft("3c6444"))["type"] == "A320" and not db.pause.active()

    session = Session(Response(429, headers={"X-Rate-Limit-Retry-After-Seconds": "7200"}), Response(200, None),
                      Response(200, {"callsign": "DLH3", "path": [[1, 52.36]]}))
    origins = Origins(session, cache, load_airports(DATA))
    assert asyncio.run(origins.origin("3c6444", "DLH1")) == {} == asyncio.run(origins.origin("3c6444", "DLH2"))
    assert len(session.timeouts) == 1 and origins.pause.until - time.time() > 7000
    origins.pause.until = 0
    for callsign in ("DLH2", "DLH3", "DLH3"):                   # leere und verstümmelte Spur: gemerkt, kein Absturz
        assert asyncio.run(origins.origin("3c6444", callsign)) == {}
    assert len(session.timeouts) == 3


def test_a_source_that_stalls_after_the_headers_gets_a_break_too(tmp_path):
    class Stalled(Response):
        async def json(self, content_type=None):
            raise TimeoutError

    session = Session(Stalled(200), Stalled(200), Stalled(200))
    db = AdsbDb(session, "https://adsbdb", Cache(make_db(tmp_path)))
    for callsign in ("DLH1", "DLH2", "DLH3", "DLH4"):
        assert asyncio.run(db.route(callsign)) == {}
    assert len(session.timeouts) == 3 and db.pause.active()


def test_pause_grows_up_to_ten_minutes():
    p = Pause()
    p.failed("a")
    p.failed("b")
    assert not p.active("c")
    for n, wait in enumerate((60, 120, 240, 480, 600, 600)):
        p.failed(f"q{n}")
        assert p.active("c") and 0 <= wait - (p.until - time.time()) < 5
    p.worked()
    assert not p.active("c")


def test_one_question_the_source_fails_on_does_not_stop_the_others():
    p = Pause()
    for bad in ("callsign/XYZ1", "callsign/XYZ2"):
        p.failed(bad)
        assert p.active(bad) and not p.active("callsign/DLH1")
    p.worked()
    p.failed("callsign/XYZ3")
    assert not p.active("callsign/DLH1") and p.active("callsign/XYZ1")


def test_an_empty_answer_is_an_error_in_health():
    lol = AdsbLol(Session(Response(200, None)))
    with pytest.raises(RuntimeError, match="leere Antwort"):
        asyncio.run(lol.fetch(52.4, 13.6, 80))
    assert lol.last_error == "leere Antwort" and not lol.last_ok
    sky = OpenSky(Session(Response(200, None)), "", "")
    with pytest.raises(AttributeError):
        asyncio.run(sky.fetch((52, 13, 53, 14)))
    assert sky.last_error and not sky.last_ok


def test_adsbfi_speaks_the_same_format_at_most_once_per_second(monkeypatch):
    """adsb.fi: eigene Adresse, gleiche Antwort; laut Nutzungsregeln höchstens ein Abruf pro Sekunde, auch wenn
    zwei Regionen direkt nacheinander dran sind."""
    urls, slept = [], []

    class Fi(Session):
        def get(self, url, **kw):
            urls.append(url)
            return super().get(url, **kw)

    async def sleep(s):
        slept.append(s)

    monkeypatch.setattr("flightpanel.adsblol.asyncio.sleep", sleep)
    fi = AdsbFi(Fi(Response(200, {"ac": [AC]}), Response(200, {"ac": []})))

    async def run():
        assert [s.callsign for s in await fi.fetch(52.4, 13.6, 80)] == ["DLH4T"]
        assert await fi.fetch(47.73, 10.32, 40) == []

    asyncio.run(run())
    assert urls == ["https://opendata.adsb.fi/api/v3/lat/52.4000/lon/13.6000/dist/44",
                    "https://opendata.adsb.fi/api/v3/lat/47.7300/lon/10.3200/dist/22"]
    assert len(slept) == 1 and 0.9 < slept[0] <= 1.1
    assert "52.4000" not in without_urls(f"Fehler bei {urls[0]}, nochmal")


def response_error(url: str) -> aiohttp.ClientResponseError:
    """Ein Fehler, wie raise_for_status() ihn wirft: Er nennt die ganze Anfrage samt Parametern."""
    info = aiohttp.RequestInfo(URL(url), "GET", CIMultiDictProxy(CIMultiDict()), URL(url))
    return aiohttp.ClientResponseError(info, (), status=400, message="Bad Request")


def test_error_texts_name_the_server_but_not_the_request():
    """OpenSky und adsb.lol tragen Mittelpunkt und Umkreis des Abrufs in der Adresse, also ungefähr das Fenster."""
    e = response_error("https://opensky-network.org/api/states/all?lamin=52.1234&lomin=13.0001&lamax=52.9&lomax=13.9")
    assert "52.1234" in str(e)                                   # so käme es sonst in Log, /health und /issues
    text = error_text(e)
    assert "52.1234" not in text and "13.0001" not in text
    assert "400" in text and "https://opensky-network.org/…" in text
    point = "Fehler bei https://api.adsb.lol/v2/point/52.5200/13.4000/22, nochmal"
    assert without_urls(point) == "Fehler bei https://api.adsb.lol/…, nochmal"
    assert error_text(TimeoutError()) == "TimeoutError"


def hosts_in(text: str) -> set[str]:
    """Die Server aller Adressen in einem Text, genau verglichen statt als Textstück gesucht."""
    return {URL(u).host for u in re.findall(r"https?://[^\s'\"\\]+", text)}


def test_issues_never_store_a_request_url(tmp_path):
    issues = Issues(make_db(tmp_path))
    issues.source_error("opensky", "400, url='https://opensky-network.org/api/states/all?lamin=52.1234'")
    issues.note("source_error", "adsblol", error="https://api.adsb.lol/v2/point/52.5200/13.4000/22")
    text = json.dumps(issues.report())
    assert "52.1234" not in text and "52.5200" not in text
    assert hosts_in(text) == {"opensky-network.org", "api.adsb.lol"}


def test_issues_from_before_the_change_show_no_address_either(tmp_path):
    """Einträge von früher tragen die ganze Adresse, in der Datenbank wie in einer alten issues.json. note() kürzt nur,
    was neu dazukommt; report() und damit /issues kürzt auch das Alte."""
    window = "https://opensky-network.org/api/states/all?lamin=52.1234&lomin=13.0001&lamax=52.9&lomax=13.9"
    point = "https://api.adsb.lol/v2/point/52.5200/13.4000/22"
    rest = {"seen": 3, "days": 2, "first": 1.7e9, "last": 1.7e9, "callsigns": []}
    db = make_db(tmp_path)
    db.execute("INSERT INTO issues (key, data) VALUES (?, ?)", ("source_error:opensky", json.dumps(
        {"kind": "source_error", "key": "opensky", **rest, "example": {"error": f"400, url='{window}'"}})))
    issues = Issues(db)                                       # lädt die Zeile aus der Datenbank, wie sie steht
    issues.load_legacy({"items": {"source_error:adsblol": {
        "kind": "source_error", "key": "adsblol", **rest, "example": {"error": f"Timeout bei {point}"}}}})
    text = json.dumps(issues.report())
    assert "52.1234" not in text and "13.0001" not in text    # die Zeile aus der Datenbank
    assert "52.5200" not in text and "13.4000" not in text    # der Eintrag aus der alten issues.json
    assert hosts_in(text) == {"opensky-network.org", "api.adsb.lol"}


def test_a_connection_timeout_names_the_host_but_not_the_point_of_adsblol(caplog):
    """aiohttp schreibt die ganze Adresse in den ConnectionTimeoutError, bei adsb.lol samt Mittelpunkt und Umkreis.
    last_error geht in /health, beim ersten Versuch in die Zeile "zweiter Versuch" im Log."""
    url = "https://api.adsb.lol/v2/point/52.4000/13.6000/44"
    session = Session(*(aiohttp.ConnectionTimeoutError(f"Connection timeout to host {url}") for _ in range(2)))
    lol = AdsbLol(session)
    with caplog.at_level("INFO"), pytest.raises(aiohttp.ConnectionTimeoutError):
        asyncio.run(lol.fetch(52.4, 13.6, 80))
    assert len(session.timeouts) == 2 and "zweiter Versuch" in caplog.text
    assert "52.4000" not in lol.last_error and "13.6000" not in lol.last_error
    assert hosts_in(lol.last_error) == {"api.adsb.lol"}
    assert "52.4000" not in caplog.text and "13.6000" not in caplog.text


def test_a_connection_timeout_names_the_host_but_not_the_window_of_opensky():
    """Bei OpenSky stehen die Grenzen der Box in der Adresse, die aiohttp in den ConnectionTimeoutError schreibt.
    last_error geht in /health."""
    url = "https://opensky-network.org/api/states/all?lamin=52.1234&lomin=13.0001&lamax=52.9000&lomax=13.9000"
    sky = OpenSky(Session(aiohttp.ConnectionTimeoutError(f"Connection timeout to host {url}")), "", "")
    with pytest.raises(aiohttp.ConnectionTimeoutError):
        asyncio.run(sky.fetch((52.1234, 13.0001, 52.9, 13.9)))
    assert "52.1234" not in sky.last_error and "13.0001" not in sky.last_error
    assert hosts_in(sky.last_error) == {"opensky-network.org"}

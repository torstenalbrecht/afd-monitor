"""Archivierer: Plattform, Telegram-Loeschung, Statuscodes, Wayback-Antwort, Zeitbudget."""
import time
from types import SimpleNamespace

from app.pipeline import archiver as A


def test_platform():
    assert A.platform("https://t.me/afdkanal/123") == "telegram"
    assert A.platform("https://x.com/AfD/status/1") == "x"
    assert A.platform("https://twitter.com/AfD/status/1") == "x"
    assert A.platform("https://www.afd.de/x") == "web"


def test_telegram_embed_url():
    assert A.telegram_embed_url("https://t.me/afdkanal/123") == "https://t.me/afdkanal/123?embed=1&mode=tme"
    assert A.telegram_embed_url("https://t.me/s/afdkanal/45") == "https://t.me/afdkanal/45?embed=1&mode=tme"
    assert A.telegram_embed_url("https://t.me/afdkanal") is None


def test_telegram_state():
    ok = '<div class="tgme_widget_message text_not_supported_wrap js-widget_message">Text</div>'
    gone = '<div class="tgme_widget_message_error">Post not found</div>'
    assert A.telegram_state(200, ok) == A.ALIVE
    assert A.telegram_state(200, gone) == A.DELETED
    assert A.telegram_state(404, "") == A.DELETED
    assert A.telegram_state(429, "") == A.UNKNOWN
    assert A.telegram_state(200, "<html>irgendwas</html>") == A.UNKNOWN


def test_http_state():
    assert A.http_state(200) == A.ALIVE and A.http_state(301) == A.ALIVE
    assert A.http_state(404) == A.DELETED and A.http_state(410) == A.DELETED
    for s in (401, 403, 429, 500, 503):
        assert A.http_state(s) == A.UNKNOWN      # frueher: alles >= 400 galt als geloescht


def test_check_x_wird_nicht_geprueft():
    assert A._check("https://x.com/AfD/status/1") == A.UNKNOWN


def test_wayback_url():
    r = SimpleNamespace(headers={"Content-Location": "/web/20261206120000/https://t.me/a/1"}, url="")
    assert A.wayback_url(r) == "https://web.archive.org/web/20261206120000/https://t.me/a/1"
    r = SimpleNamespace(headers={}, url="https://web.archive.org/web/20261206120000/https://t.me/a/1")
    assert A.wayback_url(r) == "https://web.archive.org/web/20261206120000/https://t.me/a/1"
    r = SimpleNamespace(headers={}, url="https://web.archive.org/save/")
    assert A.wayback_url(r) is None


def test_budget():
    assert A.Budget(1).left()
    b = A.Budget(0)
    time.sleep(0.01)
    assert not b.left()


def test_wayback_bremse(monkeypatch):
    calls = []

    def fake(url):
        calls.append(url)
        return None, 429
    monkeypatch.setattr(A, "_submit_to_wayback", fake)
    wb = A.Wayback()
    for i in range(6):
        assert wb.submit(f"https://t.me/a/{i}") is None
    assert wb.paused and len(calls) == 3                  # nach 3 Fehlschlaegen keine Anfragen mehr


def test_wayback_erfolg_setzt_zurueck(monkeypatch):
    seq = iter([(None, 503), (None, 503), ("https://web.archive.org/web/1/x", 200), (None, 503), (None, 503)])
    monkeypatch.setattr(A, "_submit_to_wayback", lambda url: next(seq))
    wb = A.Wayback()
    for _ in range(5):
        wb.submit("https://x")
    assert not wb.paused


def test_wait_for_slot(monkeypatch):
    monkeypatch.setattr(A.time, "sleep", lambda s: None)
    monkeypatch.delenv("ARCHIVE_ORG_ACCESS_KEY", raising=False)
    assert A.wait_for_slot(get=lambda: {"available": 0})          # ohne Schluessel: nicht fragen
    monkeypatch.setenv("ARCHIVE_ORG_ACCESS_KEY", "k"); monkeypatch.setenv("ARCHIVE_ORG_SECRET", "s")
    seq = iter([{"available": 0}, {"available": 0}, {"available": 2}])
    assert A.wait_for_slot(get=lambda: next(seq))
    assert not A.wait_for_slot(max_wait=20, get=lambda: {"available": 0})
    assert not A.wait_for_slot(get=lambda: {"available": 0, "daily_captures": 30000, "daily_captures_limit": 30000})


def test_public_url(monkeypatch):
    monkeypatch.delenv("NITTER_BASE_URL", raising=False)
    monkeypatch.setenv("NITTER_HOSTS", "nitter.example.org")
    assert (A.public_url("https://nitter.example.org/PetrBystronAfD/status/2130692559781650461#m")
            == "https://x.com/PetrBystronAfD/status/2130692559781650461")
    monkeypatch.setenv("NITTER_BASE_URL", "http://nitter:8080")
    assert A.public_url("http://nitter:8080/AfD/status/1") == "https://x.com/AfD/status/1"
    assert A.public_url("https://t.me/afd/1#x") == "https://t.me/afd/1"
    assert A.public_url("https://www.afd.de/a") == "https://www.afd.de/a"


def test_archivable():
    assert not A.archivable("https://news.google.com/rss/articles/CBMi?oc=5")
    assert A.archivable("https://t.me/afd/1")


def test_sperre_stoppt_sofort(monkeypatch):
    calls = []
    monkeypatch.setattr(A, "_submit_to_wayback", lambda u: (calls.append(u), (None, "blocked: [Errno 111] refused"))[1])
    wb = A.Wayback()
    wb.submit("https://t.me/a/1"); wb.submit("https://t.me/a/2")
    assert wb.paused and len(calls) == 1


def test_job_ergebnis():
    assert A.split_result("job:spn2-abc") == (None, "spn2-abc")
    assert A.split_result("https://web.archive.org/web/1/x") == ("https://web.archive.org/web/1/x", None)
    assert A.split_result(None) == (None, None)
    assert A.snapshot_url({"status": "success", "timestamp": "20261210120000",
                           "original_url": "https://t.me/a/1"}) == "https://web.archive.org/web/20261210120000/https://t.me/a/1"
    assert A.snapshot_url({"status": "pending"}) is None
    assert A.snapshot_url({"status": "error", "status_ext": "error:blocked-url"}) is None


def test_screenshot_url(monkeypatch):
    monkeypatch.setenv("NITTER_HOSTS", "xitter.example.org")
    monkeypatch.delenv("NITTER_INTERNAL_URL", raising=False)
    assert A.screenshot_url("https://xitter.example.org/RLP_AfD/status/1#m") == "http://nitter:8080/RLP_AfD/status/1"
    assert A.screenshot_url("https://t.me/a/1") == "https://t.me/a/1"


def test_is_document():
    assert A.is_document("https://dserver.bundestag.de/btd/21/096/2109689.pdf")
    assert not A.is_document("https://t.me/afd/1")


def test_throttle(monkeypatch):
    slept = []
    monkeypatch.setattr(A.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(A, "MIN_INTERVAL", 8.0)
    A._last_request = 0.0
    A._throttle(); A._throttle()
    assert slept and 7.0 < slept[-1] <= 8.0


def test_archive_sources(monkeypatch):
    monkeypatch.delenv("ARCHIVE_SOURCES", raising=False)
    src = A.archive_sources()
    assert "telegram" in src and "rss" in src and "presse" not in src and "bundestag" not in src
    monkeypatch.setenv("ARCHIVE_SOURCES", "telegram, presse")
    assert A.archive_sources() == ["telegram", "presse"]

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

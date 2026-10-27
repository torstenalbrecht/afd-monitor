import os
import threading
import time
from datetime import datetime, timedelta, timezone

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import httpx

from app.collectors import rss_collector as R

NOW = datetime.now(timezone.utc)


def _rss(title):
    d = NOW.strftime("%a, %d %b %Y %H:%M:%S +0000")
    return (f'<?xml version="1.0"?><rss version="2.0"><channel><title>{title}</title>'
            f'<item><title>Beitrag</title><link>https://x/{title}</link><pubDate>{d}</pubDate></item></channel></rss>')


def test_parallel_with_timeout_host_limit_and_invalid_urls(monkeypatch, caplog):
    import logging
    feeds = [f"http://nitter:8080/k{i}/rss" for i in range(6)] + ["https://langsam.example/feed", "https://weg.example/feed",
             "http://www.wochen Post.de/artikel/x"]
    chans = [type("C", (), {"handle": f, "bundesland": None, "category": None})() for f in feeds]
    monkeypatch.setattr("app.regions.get_active_channels", lambda db, kind: chans)
    monkeypatch.setattr("app.db.SessionLocal", lambda: type("S", (), {"close": lambda self: None})())
    active, peak, lock = {"nitter": 0}, {"nitter": 0}, threading.Lock()

    def handler(request):
        host = request.url.host
        if host == "weg.example":
            raise httpx.ConnectTimeout("timeout", request=request)
        if host == "nitter":
            with lock:
                active["nitter"] += 1
                peak["nitter"] = max(peak["nitter"], active["nitter"])
            time.sleep(0.05)
            with lock:
                active["nitter"] -= 1
        return httpx.Response(200, text=_rss(request.url.path.strip("/").replace("/", "_")))
    real = httpx.Client
    monkeypatch.setattr(R.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    caplog.set_level(logging.INFO)
    items = R.RSSCollector().collect()
    assert len(items) == 7                                     # 6 Nitter + langsam; weg.example + ungueltige fehlen
    assert peak["nitter"] <= R.HOST_LIMIT                      # eigene Nitter-Instanz nie mit mehr als 2 gleichzeitig
    assert "1 ungueltige Feed-Adressen" in caplog.text and "(1 fehlgeschlagen, 0 uebersprungen)" in caplog.text


def test_dead_host_is_skipped_after_repeated_failures(monkeypatch, caplog):
    import logging
    feeds = [f"http://nitter:8080/k{i}/rss" for i in range(20)] + ["https://gut.example/feed"]
    chans = [type("C", (), {"handle": f, "bundesland": None, "category": None})() for f in feeds]
    monkeypatch.setattr("app.regions.get_active_channels", lambda db, kind: chans)
    monkeypatch.setattr("app.db.SessionLocal", lambda: type("S", (), {"close": lambda self: None})())
    calls = {"nitter": 0}

    def handler(request):
        if request.url.host == "nitter":
            calls["nitter"] += 1
            return httpx.Response(404, request=request)
        return httpx.Response(200, text=_rss("gut"))
    real = httpx.Client
    monkeypatch.setattr(R.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    caplog.set_level(logging.INFO)
    items = R.RSSCollector().collect()
    assert len(items) == 1
    assert calls["nitter"] <= R.HOST_FAIL_LIMIT + R.HOST_LIMIT            # nicht alle 20 abgefragt
    assert "nitter antwortet nicht" in caplog.text and "nitter HTTP 404" in caplog.text

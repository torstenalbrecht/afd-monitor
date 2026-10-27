import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app import textclean as T


def test_safe_markdown_strips_script_and_js_links():
    out = str(T.safe_markdown('# T\n\n<img src=x onerror="alert(1)"> **fett** [a](javascript:alert(2)) [b](https://ok.example)'))
    assert "onerror" not in out and "<img" not in out and "javascript:" not in out
    assert "<strong>fett</strong>" in out and 'href="https://ok.example"' in out


def test_summary_template_has_no_client_side_markdown():
    src = open("app/templates/summary.html").read()
    assert "innerHTML" not in src and "marked" not in src


@pytest.mark.parametrize("url,ok", [("https://a.example/x", True), ("/intern", True), ("#top", True),
                                    ("javascript:alert(1)", False), ("JaVaScRiPt:x", False), ("//evil.example", False),
                                    ("data:text/html,x", False), (None, False)])
def test_safe_href(url, ok):
    assert (T.safe_href(url) == url) is ok


def test_admin_hidden_for_tor_peer_even_with_clearnet_host(monkeypatch):
    monkeypatch.setattr(main, "_tor_ips", lambda: {"testclient"})
    c = TestClient(main.app)
    r = c.get("/admin/channels", headers={"host": "afd-monitor.de", "CF-Connecting-IP": "1.2.3.4"})
    assert r.status_code == 404


def test_client_ip_ignores_headers_over_tor(monkeypatch):
    from starlette.requests import Request
    req = Request({"type": "http", "headers": [(b"cf-connecting-ip", b"9.9.9.9")], "client": ("172.18.0.8", 1)})
    monkeypatch.setattr(main, "_tor_ips", lambda: {"172.18.0.8"})
    assert main._client_ip(req) == "tor"
    monkeypatch.setattr(main, "_tor_ips", lambda: set())
    assert main._client_ip(req) == "9.9.9.9"


def test_cross_site_admin_post_rejected(monkeypatch):
    monkeypatch.setattr(main, "ADMIN_SECRET", "geheim")
    c = TestClient(main.app)
    r = c.post("/admin/login", data={"secret": "geheim"}, headers={"sec-fetch-site": "cross-site"}, follow_redirects=False)
    assert r.status_code == 403
    r = c.post("/admin/login", data={"secret": "geheim"}, headers={"origin": "https://evil.example"}, follow_redirects=False)
    assert r.status_code == 403
    main._login_fails.clear()
    r = c.post("/admin/login", data={"secret": "geheim"}, headers={"sec-fetch-site": "same-origin"}, follow_redirects=False)
    assert r.status_code == 303


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434/api/tags", "http://localhost/", "http://169.254.169.254/latest/",
                                 "http://10.0.0.5/"])
def test_link_follower_refuses_internal_targets(url):
    from app.pipeline import link_follower as L
    with pytest.raises(L.BlockedURL):
        L._check_public(httpx.Request("GET", url))


def test_heavy_analysis_runs_once_and_whitelists_days(monkeypatch):
    seen = []
    import app.pipeline.anfragen_analyse as A
    monkeypatch.setattr(A, "get_cached_analyse", lambda db, tage: None)
    monkeypatch.setattr(A, "analyse_anfragen", lambda db, tage: seen.append(tage) or {"x": 1})
    c = TestClient(main.app)
    assert c.get("/api/v1/anfragen?tage=99999").json() == {"x": 1} and seen == [90]
    main._heavy_locks["anfragen"].acquire()
    try:
        assert c.get("/api/v1/anfragen").status_code == 503
    finally:
        main._heavy_locks["anfragen"].release()


def test_viral_alerts_not_public(monkeypatch):
    monkeypatch.setattr(main, "ADMIN_SECRET", "geheim")
    c = TestClient(main.app)
    for old in ("/api/v1/viral-alerts", "/feed/viral-alerts.rss"):
        assert c.get(old).status_code == 404
    for new in ("/admin/api/viral-alerts", "/admin/feed/viral-alerts.rss"):
        assert c.get(new).status_code == 401
    assert "/api/v1/viral-alerts" not in c.get("/openapi.json").text

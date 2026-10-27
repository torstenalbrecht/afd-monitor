import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")


def _client():
    from fastapi.testclient import TestClient
    from app import main
    return TestClient(main.app)


def test_public_review_endpoint_is_gone():
    c = _client()
    r = c.post("/candidates/abc/review", data={"decision": "approved"}, follow_redirects=False)
    assert r.status_code in (404, 405)
    r = c.get("/candidates", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/admin/candidates"
    assert "/candidates" not in c.get("/robots.txt").text


def test_admin_review_requires_login(monkeypatch):
    from app import main
    monkeypatch.setattr(main, "ADMIN_SECRET", "geheim")
    r = _client().post("/admin/candidates/abc/review", data={"decision": "approved"}, follow_redirects=False)
    assert r.status_code == 401


def test_candidate_handle_validation():
    from app.main import _candidate_handle_error as E
    assert E("telegram", "AfD_Bund") is None
    assert E("telegram", "https://apollo-news.net/irgendein-artikel/")
    assert E("telegram", "rss:AfD Hannover / @AfdHannover")
    assert E("rss", "https://example.org/feed") is None and E("rss", "kein feed")
    assert E("rss", "http://nitter:8080/AfDimBundestag/rss") is None          # interner Nitter-Dienst
    assert E("rss", "http://rss-bridge/?action=display&bridge=TikTokBridge") is None
    assert E("rss", "javascript:alert(1)") and E("rss", "http://nitter:8080/a b")


def test_agent_proposal_downgrades_fake_telegram():
    import sys
    import types
    from types import SimpleNamespace
    sys.modules.setdefault("trafilatura", types.ModuleType("trafilatura"))   # in der Testumgebung nicht installiert
    from app.agent import tools
    added = []
    db = SimpleNamespace(scalars=lambda q: SimpleNamespace(first=lambda: None), add=added.append, flush=lambda: None)
    tools._do_propose(db, SimpleNamespace(id=1), {"url": "https://apollo-news.net/x/", "kind": "telegram", "reason": "r"})
    tools._do_propose(db, SimpleNamespace(id=1), {"url": "https://t.me/AfD_Bund", "kind": "telegram", "reason": "r"})
    assert [a.kind for a in added] == ["other", "telegram"]

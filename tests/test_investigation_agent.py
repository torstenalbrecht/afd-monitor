import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import sys
import types

import httpx

sys.modules.setdefault("trafilatura", types.ModuleType("trafilatura"))   # in der Testumgebung nicht installiert
from app.agent import investigation_agent as A


class FakePost:
    def __init__(self, i):
        self.id, self.source, self.channel_or_account, self.text = i, "telegram", "k", "Text"
        from datetime import datetime, timezone
        self.published_at = datetime.now(timezone.utc)
        self.agent_reviewed_at = None


class FakeDB:
    def __init__(self, posts): self.posts, self.commits = posts, 0
    def scalars(self, q): return self.posts
    def commit(self): self.commits += 1


def test_unreachable_ollama_leaves_posts_open_and_stops(monkeypatch, caplog):
    calls = []

    class Down:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, *a, **k):
            calls.append(1)
            raise httpx.ConnectError("Connection refused")

    monkeypatch.setattr(httpx, "Client", Down)
    posts = [FakePost(i) for i in range(5)]
    assert A.investigate_pending(FakeDB(posts)) == 0
    assert len(calls) == 1                                       # nach dem ersten Fehler Schluss, nicht 5x
    assert all(p.agent_reviewed_at is None for p in posts)       # nichts faelschlich als untersucht markiert
    assert "nicht erreichbar" in caplog.text and "OLLAMA_BASE_URL" in caplog.text


def test_time_budget_stops_early(monkeypatch, caplog):
    import logging
    calls = []
    monkeypatch.setattr(A, "investigate_post", lambda db, post, deadline=None: calls.append(post.id))
    posts = [FakePost(i) for i in range(5)]
    caplog.set_level(logging.INFO)
    assert A.investigate_pending(FakeDB(posts), max_seconds=0) == 0
    assert calls == [] and "Zeitbudget" in caplog.text
    assert A.investigate_pending(FakeDB(posts), max_seconds=60) == 5


def test_extract_urls_skips_broken_links():
    import sys, types
    sys.modules.setdefault("trafilatura", types.ModuleType("trafilatura"))
    from app.pipeline.link_follower import extract_urls
    assert extract_urls("kaputt http://[abc und ok https://example.org/x") == ["https://example.org/x"]

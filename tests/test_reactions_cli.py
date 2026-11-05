import os
from datetime import datetime, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from app.pipeline import reactions as R


@pytest.fixture()
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import models  # noqa: F401
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def _viral(db):
    from app import models as m
    p = m.Post(source="rss", source_id="1", channel_or_account="konto", text="Text des Posts",
               url="https://twitter.com/konto/status/1", published_at=datetime.now(timezone.utc), content_hash="h1")
    db.add(p); db.flush()
    r = m.PostReaction(post_id=p.id, like_count=100, retweet_count=20, reply_count=300, quote_count=5,
                       is_viral_alert=True, alert_reason="Ratio")
    db.add(r); db.commit()
    return p, r


def test_viral_routes_work_with_real_columns(db, monkeypatch):
    import app.main as main
    _viral(db)
    monkeypatch.setattr(main, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    data = main.api_viral_alerts_json(limit=10)
    assert data["total"] == 1 and data["items"][0]["reaction_count"] == 425
    rss = main.feed_viral_alerts_rss()
    body = rss.body.decode() if hasattr(rss, "body") else str(rss)
    assert "Viral-Alert: konto" in body and "Reaktionen: 425" in body


def test_diagnose_reports_missing_nitter_and_counts(db, monkeypatch):
    _viral(db)
    monkeypatch.setattr(R, "_get_nitter_instances", lambda: [])
    text = "\n".join(R.diagnose(db))
    assert "NICHT GESETZT" in text and "Posts mit Twitter/X-Adresse: 1" in text and "post_reactions: 1" in text


def test_diagnose_testabruf(db, monkeypatch):
    _viral(db)
    monkeypatch.setattr(R, "_get_nitter_instances", lambda: ["https://n.example"])
    monkeypatch.setattr(R, "_fetch_stats_with_fallback", lambda url, idx: {"like_count": 7})
    assert "{'like_count': 7}" in "\n".join(R.diagnose(db))
    monkeypatch.setattr(R, "_fetch_stats_with_fallback", lambda url, idx: None)
    assert "KEINE ZAHLEN" in "\n".join(R.diagnose(db))


def test_collectors_copy_in_sync():
    import pathlib
    a = pathlib.Path(R.__file__).read_text()
    b = (pathlib.Path(R.__file__).parent.parent / "collectors" / "reactions.py").read_text()
    assert a == b


NITTER_NEW = """<html><head><title>Jahn Team / X</title></head><body>
<div class="main-tweet"><div class="timeline-item"><div class="tweet-body">
<div class="tweet-stats">
 <span class="tweet-stat"><div class="icon-container"><span class="icon-comment" title=""></span> 12</div></span>
 <span class="tweet-stat"><div class="icon-container"><span class="icon-retweet" title=""></span> 1,234</div></span>
 <span class="tweet-stat"><div class="icon-container"><span class="icon-quote" title=""></span></div></span>
 <span class="tweet-stat"><div class="icon-container"><span class="icon-heart" title=""></span> 5.6K</div></span>
</div></div></div></div>
<div class="replies"><div class="tweet-stats"><span class="tweet-stat"><div class="icon-container"><span class="icon-heart"></span> 999</div></span></div></div>
</body></html>"""

NITTER_OLD = ('<span class="icon-comment" title=""></span><span class="x">7</span>'
              '<span class="icon-heart" title=""></span><span class="x">9</span>')


def test_parse_current_nitter_layout_reads_main_tweet_only_and_zero_means_zero():
    st = R._parse_nitter_stats(NITTER_NEW)
    assert st == {"reply_count": 12, "retweet_count": 1234, "quote_count": 0, "like_count": 5600}


def test_parse_old_layout_fallback_and_garbage():
    assert R._parse_nitter_stats(NITTER_OLD) == {"reply_count": 7, "like_count": 9}
    assert R._parse_nitter_stats("<html>nichts</html>") == {} and R._parse_nitter_stats("") == {}


def test_stats_snippet():
    assert "tweet-stat" in R.stats_snippet(NITTER_NEW)
    assert "Titel: Nur ein Titel" in R.stats_snippet("<title>Nur ein Titel</title>")


def test_pending_saves_nothing_without_numbers(db, monkeypatch):
    from app import models as m
    p = m.Post(source="rss", source_id="1", channel_or_account="k", text="t", url="https://n.example/k/status/1#m",
               published_at=datetime.now(timezone.utc), content_hash="h")
    db.add(p); db.commit()
    monkeypatch.setattr(R, "_get_nitter_instances", lambda: ["https://n.example"])
    monkeypatch.setattr(R, "_fetch_stats_with_fallback", lambda url, idx: {})
    monkeypatch.setattr(R, "submit_and_wait", lambda reqs: pytest.fail("kein Modellaufruf ohne Zahlen"))
    assert R.process_pending_reactions(db) == 0
    assert db.query(m.PostReaction).count() == 0                 # sonst wuerde der Post nie wieder versucht
    monkeypatch.setattr(R, "_fetch_stats_with_fallback", lambda url, idx: {"like_count": 3, "reply_count": 1})
    monkeypatch.setattr(R, "submit_and_wait", lambda reqs: {"reaction-0": '{"sentiment":"neutral","note":"x"}'})
    assert R.process_pending_reactions(db) == 1
    assert db.query(m.PostReaction).one().like_count == 3


class _Resp:
    def __init__(self, code, text="", headers=None):
        self.status_code, self.text, self.headers = code, text, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _client(responses, calls):
    class C:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url):
            calls.append(url)
            return responses.pop(0)
    return C


@pytest.fixture()
def fresh_limits(monkeypatch):
    monkeypatch.setattr(R, "REQUEST_GAP", 0.0)
    monkeypatch.setattr(R, "_blocked_until", [0.0])
    monkeypatch.setattr(R, "_last_request", [0.0])


def test_429_pauses_instance_and_stops_further_requests(fresh_limits, monkeypatch):
    calls = []
    monkeypatch.setattr(R.httpx, "Client", _client([_Resp(429, headers={"retry-after": "120"}), _Resp(200, NITTER_NEW)], calls))
    url = "https://n.example/k/status/1"
    assert R.fetch_status_html(url, "https://n.example") is None
    assert R.rate_limited() is True
    assert R.fetch_status_html(url, "https://n.example") is None          # gedrosselt: kein zweiter Request
    assert len(calls) == 1


def test_note_rate_limit_bounds(fresh_limits):
    R.note_rate_limit("1")
    assert 25 < R._blocked_until[0] - R.time.monotonic() <= 31             # mindestens 30 s
    R.note_rate_limit("99999")
    assert R._blocked_until[0] - R.time.monotonic() <= 901                 # hoechstens 15 min
    R.note_rate_limit("kaputt")
    assert 55 < R._blocked_until[0] - R.time.monotonic() <= 61             # Standard 60 s


def test_pending_loop_aborts_after_429(db, fresh_limits, monkeypatch):
    from app import models as m
    for k in range(5):
        db.add(m.Post(source="rss", source_id=str(k), channel_or_account="k", text="t",
                      url=f"https://n.example/k/status/{k}#m", published_at=datetime.now(timezone.utc), content_hash=f"h{k}"))
    db.commit()
    calls = []
    monkeypatch.setattr(R, "_get_nitter_instances", lambda: ["https://n.example"])
    monkeypatch.setattr(R.httpx, "Client", _client([_Resp(429)] * 5, calls))
    monkeypatch.setattr(R, "submit_and_wait", lambda reqs: pytest.fail("kein Modellaufruf"))
    assert R.process_pending_reactions(db) == 0
    assert len(calls) == 1 and db.query(m.PostReaction).count() == 0       # nach dem ersten 429 Schluss


def test_pace_waits_between_requests(monkeypatch):
    slept = []
    monkeypatch.setattr(R, "REQUEST_GAP", 3.0)
    monkeypatch.setattr(R, "_last_request", [R.time.monotonic()])
    monkeypatch.setattr(R.time, "sleep", lambda s: slept.append(s))
    R._pace()
    assert slept and 2.0 < slept[0] <= 4.1


def test_nitter_status_404_streak_stops_the_run(monkeypatch, caplog):
    import httpx
    from app.pipeline import reactions as R
    monkeypatch.setattr(R, "REQUEST_GAP", 0)
    monkeypatch.setattr(R.random, "random", lambda: 0)
    R._blocked_until[0] = 0.0
    R._fail_streak[0] = 0
    calls = []
    real = httpx.Client

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(404, request=req)
    monkeypatch.setattr(R.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    for i in range(20):
        R.fetch_status_html(f"https://x.example/u/status/{i}", "http://nitter:8080")
    assert len(calls) == R.FAIL_LIMIT                       # danach keine Abrufe mehr in diesem Lauf
    assert caplog.text.count("Nitter-Abruf fehlgeschlagen") == 3 and "in Folge nicht abrufbar" in caplog.text
    R._blocked_until[0] = 0.0


def test_reaction_limits_from_env(monkeypatch):
    from app.pipeline import reactions as R
    monkeypatch.setenv("SNAPSHOT_HOURS", "24, 6,abc")
    assert R._env_hours() == [6, 24]
    monkeypatch.setenv("SNAPSHOT_HOURS", "1,6,24,168")
    assert R._env_hours() == [1, 6, 24, 168]
    monkeypatch.setenv("REACTIONS_LIMIT", "kaputt")
    assert R._env_int("REACTIONS_LIMIT", 30) == 30

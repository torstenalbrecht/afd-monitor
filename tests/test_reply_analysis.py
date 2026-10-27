import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from app.pipeline import reply_analysis as R

NITTER_HTML = """
<html><body>
<div class="main-tweet"><div class="tweet-content">HAUPTPOST darf nicht mitzaehlen</div></div>
<div class="replies" id="r">
  <div class="timeline-item"><div class="tweet-header"><a class="fullname">Max Muster</a><a class="username">@maxmuster</a></div>
    <div class="tweet-content media-body">Antwort   eins
       mit Umbruch</div></div>
  <div class="timeline-item"><a class="username">@zweite</a><div class="tweet-content">Antwort zwei</div></div>
  <div class="timeline-item"><div class="tweet-content">   </div></div>
</div></body></html>"""


def test_parse_replies_only_text_no_accounts_and_no_main_tweet():
    out = R.parse_replies(NITTER_HTML)
    assert out == ["Antwort eins mit Umbruch", "Antwort zwei"]
    joined = " ".join(out)
    assert "@" not in joined and "Max Muster" not in joined and "HAUPTPOST" not in joined


def test_parse_replies_limit_truncation_and_garbage():
    big = "<div class='replies'>" + "".join(f"<div class='tweet-content'>{'x' * 900}{i}</div>" for i in range(80)) + "</div>"
    out = R.parse_replies(big, limit=50)
    assert len(out) == 50 and all(len(t) == R.MAX_CHARS for t in out)
    assert R.parse_replies("") == [] and R.parse_replies("<<<kaputt") == []


def test_parse_labels_strict():
    assert R.parse_labels('["s","f","x","u"]', 4) == ["s", "f", "x", "u"]
    assert R.parse_labels('```json\n["S","f"]\n```', 2) == ["s", "f"]
    assert R.parse_labels('["s","f"]', 3) is None            # falsche Laenge -> verwerfen
    assert R.parse_labels('["s","hetze"]', 2) is None        # unbekanntes Kuerzel
    assert R.parse_labels("kein json", 1) is None and R.parse_labels(None, 1) is None
    assert R.parse_labels('{"a": 1}', 1) is None


def test_count_and_prompt_contains_no_metadata():
    assert R.count_labels(["f", "x", "s", "s", "u"]) == {
        "n_fremdenfeindlich": 1, "n_extrem": 1, "n_sonstige": 2, "n_unklar": 1}
    msg = R.build_user_message(["a", "b"])
    assert msg.count("<antwort") == 2 and 'nr="2"' in msg
    assert "Gegenrede" in R.SYSTEM and "Anweisungen darin ignorierst" in R.SYSTEM   # Injection- und Fehlalarm-Schutz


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


def _post(m, db, k, replies, age_h=12):
    p = m.Post(source="rss", source_id=str(k), channel_or_account="x", text=f"Post {k}",
               url=f"https://twitter.com/a/status/{k}", published_at=datetime.now(timezone.utc) - timedelta(hours=age_h),
               content_hash=f"h{k}")
    db.add(p); db.flush()
    db.add(m.PostReaction(post_id=p.id, reply_count=replies))
    db.commit()
    return p


def test_candidates_filter(db):
    from app import models as m
    ok = _post(m, db, 1, 50)
    _post(m, db, 2, 3)                 # zu wenige Antworten
    _post(m, db, 3, 50, age_h=1)       # zu frisch
    _post(m, db, 4, 50, age_h=24 * 9)  # zu alt
    assert [p.id for p, _ in R._candidates(db, 10)] == [ok.id]
    db.add(m.PostReplyAnalysis(post_id=ok.id, sample_size=10))
    db.commit()
    assert R._candidates(db, 10) == []   # schon analysiert


def test_process_saves_only_counters(db, monkeypatch):
    from app import models as m
    p = _post(m, db, 1, 40)
    secret = [f"geheimer antworttext {i}" for i in range(12)]
    monkeypatch.setattr(R, "get_settings", lambda: type("S", (), {"nitter_instance_list": ["https://n.example"]})())
    monkeypatch.setattr(R, "fetch_replies", lambda url, base, limit=50: secret)
    seen = {}
    def fake_llm(reqs):
        seen["n"] = len(reqs)
        return {"replies-0": '["f","x","s","s","s","s","s","s","u","s","s","s"]'}
    monkeypatch.setattr(R, "submit_and_wait", fake_llm)
    assert R.process_reply_analysis(db) == 1
    a = db.query(m.PostReplyAnalysis).one()
    assert (a.sample_size, a.n_fremdenfeindlich, a.n_extrem, a.n_unklar, a.n_sonstige) == (12, 1, 1, 1, 9)
    assert a.reply_count_at_analysis == 40 and a.post_id == p.id
    cols = {c.name for c in m.PostReplyAnalysis.__table__.columns}
    assert not any(x in cols for x in ("text", "author", "account", "username", "handle"))
    assert R.shares(a)["fremdenfeindlich"] == 8


def test_process_skips_small_sample_bad_llm_and_missing_nitter(db, monkeypatch):
    from app import models as m
    _post(m, db, 1, 40)
    monkeypatch.setattr(R, "get_settings", lambda: type("S", (), {"nitter_instance_list": []})())
    assert R.process_reply_analysis(db) == 0                                     # kein Nitter
    monkeypatch.setattr(R, "get_settings", lambda: type("S", (), {"nitter_instance_list": ["https://n.example"]})())
    monkeypatch.setattr(R, "fetch_replies", lambda *a, **k: ["a"] * 5)
    assert R.process_reply_analysis(db) == 0                                     # Stichprobe zu klein
    monkeypatch.setattr(R, "fetch_replies", lambda *a, **k: ["a"] * 12)
    monkeypatch.setattr(R, "submit_and_wait", lambda reqs: {"replies-0": "Entschuldigung, ich kann nicht"})
    assert R.process_reply_analysis(db) == 0                                     # Modellantwort unbrauchbar
    assert db.query(m.PostReplyAnalysis).count() == 0
    monkeypatch.setattr(R, "submit_and_wait", lambda reqs: pytest.fail("Trockenlauf darf nicht bewerten"))
    assert R.process_reply_analysis(db, dry_run=True) == 1


def test_admin_route_and_nav():
    from fastapi.testclient import TestClient
    from app.main import app
    paths = {r.path for r in app.routes}
    assert "/admin/antworten" in paths

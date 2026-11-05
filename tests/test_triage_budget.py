import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from datetime import datetime, timedelta, timezone

import pytest

NOW = datetime.now(timezone.utc)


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
    from app.models import Post
    for i in range(10):                                   # 10 frische Telegram-Posts, neueste = 0
        s.add(Post(source="telegram", source_id=str(i), channel_or_account="k", text=f"Beitrag {i}",
                   published_at=NOW - timedelta(minutes=i), content_hash=f"h{i}"))
    s.add(Post(source="telegram", source_id="alt", channel_or_account="k", text="alt",
               published_at=NOW - timedelta(days=5), content_hash="halt"))
    s.add(Post(source="bundestag_dip", source_id="bt", channel_or_account="dip", text="Drucksache",
               published_at=NOW, content_hash="hbt"))
    s.commit()
    yield s
    s.close()


def _answer(batch_nrs, escalate=()):
    import json
    return json.dumps([{"nr": n, "relevant": True, "escalate": n in escalate, "note": "ok"} for n in batch_nrs])


def test_backlog_skipped_batches_newest_first_and_queue(db, monkeypatch):
    from app.agent import investigation_agent as A
    from app.agent import triage as T
    from app.models import Post
    monkeypatch.setenv("TRIAGE_BATCH", "4")
    sent = []

    def fake(reqs, budget_seconds=None):
        sent.extend(reqs)
        out = {"triage-0": _answer([1, 2, 3, 4], escalate={2}),
               "triage-1": "```json\n" + _answer([1, 3, 4]) + "\n```"}       # Post 2 im 2. Paket ausgelassen
        return out                                                           # Paket 3 nie angefragt (Budget)
    monkeypatch.setattr(T, "submit_and_wait", fake)
    res = T.triage_pending(db)
    assert res["skipped"] == {"old": 1, "stale": 0, "source": 1}
    assert len(sent) == 3 and 'nr="1">Quelle: telegram:k\nBeitrag 0' in sent[0]["messages"][0]["content"]
    assert (res["resolved"], res["escalated"], res["deferred"]) == (6, 1, 3)
    esc = db.query(Post).filter(Post.source_id == "1").one()
    assert esc.agent_steps_taken == T.AWAITING_AGENT and esc.agent_reviewed_at is None
    # erneuter Lauf fragt den eskalierten Post nicht noch einmal an
    sent.clear()
    monkeypatch.setattr(T, "submit_and_wait", lambda reqs, budget_seconds=None: sent.extend(reqs) or {})
    T.triage_pending(db)
    assert all("Beitrag 1\n" not in r["messages"][0]["content"] and "Beitrag 1<" not in r["messages"][0]["content"] for r in sent)
    investigated = []
    monkeypatch.setattr(A, "investigate_post", lambda db, post, deadline=None: investigated.append(post.source_id))
    assert A.investigate_pending(db, escalated_only=True) == 1 and investigated == ["1"]


def test_parse_tolerates_garbage():
    from app.agent import triage as T
    assert T._parse("kein json") == {} and T._parse(None) == {}
    assert set(T._parse('Hier: [{"nr": 2, "relevant": false}, {"nr": "x", "relevant": true}, 5]')) == {2}


def test_overflow_to_anthropic_with_daily_cap(db, monkeypatch):
    from app.agent import triage as T
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setenv("TRIAGE_BATCH", "4")
    monkeypatch.setattr(s, "triage_overflow", "anthropic")
    monkeypatch.setattr(s, "triage_overflow_max_batches_per_day", 1)
    monkeypatch.setattr(T, "submit_and_wait", lambda reqs, budget_seconds=None: {})       # Ollama schafft nichts
    sent = []

    def fake_direct(reqs):
        sent.extend(reqs)
        return {r["custom_id"]: _answer([1, 2, 3, 4]) for r in reqs}
    monkeypatch.setattr(T, "run_anthropic_direct", fake_direct)
    res = T.triage_pending(db)
    assert len(sent) == 1 and res["resolved"] == 4 and res["deferred"] == 6              # nur 1 Paket erlaubt
    sent.clear()
    T.triage_pending(db)
    assert sent == []                                                                      # Tageslimit erreicht


def test_anthropic_params_for_haiku_55(monkeypatch):
    from app import llm_batch as L
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    assert L._anthropic_model() == "claude-haiku-5-5"
    assert L._anthropic_extra("triage") == {"thinking": {"type": "disabled"}, "output_config": {"effort": "low"}}
    assert L._anthropic_extra("default")["output_config"]["effort"] == "medium"
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-haiku-4-5-20251001")
    assert L._anthropic_extra("triage") == {}                                              # altes Modell: nichts Neues senden


def test_methodik_mentions_overflow(monkeypatch):
    from fastapi.testclient import TestClient
    from app import config, main
    config.get_settings.cache_clear()
    monkeypatch.setenv("LLM_PROVIDER_TRIAGE", "ollama")
    monkeypatch.setenv("TRIAGE_OVERFLOW", "anthropic")
    c = TestClient(main.app)
    assert "übernimmt Claude (Anthropic) einen" in c.get("/methodik").text
    monkeypatch.setenv("TRIAGE_OVERFLOW", "")
    config.get_settings.cache_clear()
    t = c.get("/methodik").text
    assert "übernimmt Claude" not in t and "Diese Daten verlassen den Server nicht" in t
    config.get_settings.cache_clear()

import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import main, models as m, stats_public
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    S = sessionmaker(bind=eng)
    monkeypatch.setattr(main, "SessionLocal", S)
    monkeypatch.setattr(main, "ADMIN_SECRET", "")
    stats_public._cache.clear()
    now = datetime.now(timezone.utc)
    with S() as db:
        rows = [("telegram", None, "t.me/x/1", "SN", "migration"), ("rss", None, "https://n.example/u/status/9", None, "migration,euro"),
                ("rss", None, "https://afd.de/a", "NI", None), ("bundestag_dip", None, "https://dip/1", None, None),
                ("presse", None, "https://zeitung/x", None, "afd"), ("telegram", "umfeld", "t.me/c/2", None, None)]
        for i, (src, cat, url, bl, kw) in enumerate(rows):
            db.add(m.Post(source=src, source_id=str(i), channel_or_account=f"k{i}", text="x", url=url, bundesland=bl,
                          matched_keywords=kw, category=cat, published_at=now - timedelta(days=i), content_hash=f"h{i}"))
        db.add(m.Post(source="telegram", source_id="f", channel_or_account="k", text="x", is_filtered_out=True,
                      published_at=now, content_hash="hf"))
        db.add(m.CoordinationCluster(content_hash="c1", first_seen_at=now, last_seen_at=now, post_count=3, source_count=3,
                                     sample_text="x", is_alert=True))
        db.add(m.MonitoredChannel(kind="telegram", handle="k0", active=True))
        db.commit()
    return TestClient(main.app), S


def test_public_stats_numbers(env):
    _, S = env
    from app.stats_public import public_stats
    with S() as db:
        s = public_stats(db)
    assert s["overview"]["total"] == 6 and s["overview"]["umfeld30"] == 1        # gefilterter Post zaehlt nicht
    groups = dict(s["groups30"])
    assert groups == {"Telegram": 2, "X": 1, "Websites": 1, "Parlamente": 1, "Presse": 1}
    assert dict(s["regionen"]) == {"Sachsen": 1, "Niedersachsen": 1}
    assert dict(s["keywords"])["migration"] == 2
    assert sum(s["coordination"]["alerts"]) == 1 and s["parlament"]["bundestag"] == 1
    assert s["faktenchecks"]["total"] is None                                    # Tabelle fehlt -> leer statt Absturz
    assert len(s["timeline"]["labels"]) == 91 and sum(s["timeline"]["series"]["Telegram"]) == 2


def test_pages_render(env):
    c, _ = env
    r = c.get("/statistik")
    assert r.status_code == 200 and "Beiträge pro Tag nach Quelle" in r.text and "Sachsen" in r.text
    assert 'href="/statistik"' in r.text and "Allow: /statistik" in c.get("/robots.txt").text
    j = c.get("/api/v1/statistik").json()
    assert j["overview"]["total"] == 6
    a = c.get("/admin/daten")
    assert a.status_code == 200 and "Triage offen" in a.text and "posts" in a.text


def test_account_stats_and_csv(env):
    c, S = env
    from app.agent.triage import AWAITING_AGENT, SKIPPED_OLD
    from app import models as m
    now = datetime.now(timezone.utc)
    with S() as db:
        for i, (rev, note, steps) in enumerate([(now, "ok", 0), (now, SKIPPED_OLD, 0), (None, None, AWAITING_AGENT),
                                                (now, "Agent", 3), (None, None, None)]):
            db.add(m.Post(source="telegram", source_id=f"a{i}", channel_or_account="AfD_Test", text="x",
                          published_at=now, content_hash=f"a{i}", agent_reviewed_at=rev, agent_note=note,
                          agent_steps_taken=steps))
        db.commit()
    r = c.get("/admin/daten/konten?q=AfD_Test")
    assert r.status_code == 200 and "AfD_Test" in r.text
    from app.stats_public import account_stats
    with S() as db:
        row = account_stats(db, q="AfD_Test")["rows"][0]
    assert (row["gefunden"], row["vorgeprueft"], row["ohne_pruefung"], row["eskaliert"], row["recherchiert"],
            row["offen"]) == (5, 1, 1, 1, 1, 1)
    assert row["quote"] == 40
    csv = c.get("/admin/daten/konten?q=AfD_Test&format=csv")
    assert csv.headers["content-type"].startswith("text/csv") and "AfD_Test;telegram;5" in csv.text

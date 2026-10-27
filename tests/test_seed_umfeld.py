import json
import os

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from app import seed_umfeld as S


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


def test_seed_file_is_valid_and_every_classification_has_a_source():
    entries = S.load_entries()
    assert len(entries) >= 10
    for e in entries:
        assert e.get("name") and e.get("website"), e
        if e.get("einstufung"):
            assert (e.get("quelle") or "").startswith("http"), f"Einstufung ohne Quelle: {e['name']}"
        assert e.get("category") in ("umfeld", "partei", None)
        if e.get("feed"):
            assert e["feed"].startswith("https://")


def test_party_site_is_not_labelled_umfeld_and_reference_is_not_monitored():
    by = {e["name"]: e for e in S.load_entries()}
    assert by["Blog und Archiv AfD Bodenseekreis"]["category"] == "partei"
    assert by["Psiram"]["monitor"] is False


def test_note_never_claims_without_source():
    assert "nicht belegt" in S.build_note({"category": "umfeld", "einstufung": "x"})
    assert "nicht belegt" in S.build_note({"category": "umfeld", "quelle": "https://a"})
    n = S.build_note({"category": "umfeld", "einstufung": "Eingestuft.", "quelle": "https://a.de/b"})
    assert "Fremdeinschaetzung" in n and "https://a.de/b" in n


def test_plan_skips_entries_without_feed_and_shows_candidate():
    todo, skipped = S.plan([
        {"name": "A", "feed": "https://a.de/feed"},
        {"name": "B", "feed": None, "feed_candidate": "https://b.de/feed", "feed_status": "403"},
        {"name": "C", "feed": "https://c.de/feed", "monitor": False},
    ])
    assert [e["name"] for e in todo] == ["A"]
    assert any(n == "B" and "https://b.de/feed" in why for n, why in skipped)
    assert any(n == "C" for n, _ in skipped)


def test_seed_dry_run_apply_and_idempotent(db):
    from app import models as m
    entries = [{"name": "X", "feed": "https://x.de/feed", "category": "umfeld",
                "einstufung": "E.", "quelle": "https://q.de"}]
    assert db.query(m.MonitoredChannel).count() == 0
    assert S.seed(db, entries)[0].startswith("NEU")
    assert db.query(m.MonitoredChannel).count() == 0                    # Trockenlauf schreibt nicht
    S.seed(db, entries, apply=True)
    ch = db.query(m.MonitoredChannel).one()
    assert ch.category == "umfeld" and "https://q.de" in ch.note
    assert S.seed(db, entries, apply=True)[0].startswith("UNVERAENDERT")
    ch.note = "meine Notiz"
    ch.category = "partei"
    S.seed(db, entries, apply=True)
    db.refresh(ch)
    assert ch.category == "umfeld" and ch.note == "meine Notiz"          # Notiz bleibt

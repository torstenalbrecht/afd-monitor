import os
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from app.changelog_seed import ENTRIES, next_version, parse_version


def test_next_version():
    assert next_version(["0.8.0", "0.9.1", "0.9.0"]) == "0.10.0"
    assert next_version(["1.4.2"]) == "1.5.0"
    assert next_version(["v0.9", "0.9.1"]) == "0.10.0"
    assert next_version([]) == "0.10.0" and next_version(["kaputt"]) == "0.10.0"
    assert parse_version("0.10.0") > parse_version("0.9.9")     # numerisch, nicht als Text


def test_entries_valid():
    assert {c for c, _, _ in ENTRIES} <= {"neu", "verbesserung", "fix"}
    assert len({t.lower() for _, t, _ in ENTRIES}) == len(ENTRIES)


@pytest.fixture()
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.db import Base
    from app.models import ChangelogEntry
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng, tables=[ChangelogEntry.__table__])
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def test_seed_idempotent(db):
    from datetime import date
    from app.changelog_seed import seed
    from app.models import ChangelogEntry
    db.add(ChangelogEntry(version="0.9.1", release_date=date(2026, 9, 1), title="Alt", description="d", category="fix"))
    db.commit()
    v, n = seed(db, dry_run=True)
    assert (v, n) == ("0.10.0", len(ENTRIES)) and db.query(ChangelogEntry).count() == 1
    v, n = seed(db)
    assert v == "0.10.0" and n == len(ENTRIES) and db.query(ChangelogEntry).count() == 1 + len(ENTRIES)
    assert {e.version for e in db.query(ChangelogEntry) if e.title != "Alt"} == {"0.10.0"}
    v2, n2 = seed(db)                                             # zweiter Lauf: nichts Neues
    assert n2 == 0 and db.query(ChangelogEntry).count() == 1 + len(ENTRIES)

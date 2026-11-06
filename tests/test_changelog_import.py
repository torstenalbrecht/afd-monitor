import importlib.util
import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")


def _load():
    spec = importlib.util.spec_from_file_location("import_changelog", Path(__file__).parent.parent / "scripts/import_changelog.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_import_is_additive_and_keeps_admin_entries():
    from datetime import date
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app import models as M
    from app.db import Base
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    db.add(M.ChangelogEntry(version="0.9.5", release_date=date(2026, 10, 1), title="Von Hand", description="x", category="fix"))
    db.commit()
    m = _load()
    n = m.import_entries(db)
    assert n == len(m.ENTRIES) and db.query(M.ChangelogEntry).count() == n + 1
    assert m.import_entries(db) == 0                                   # zweiter Lauf: keine Dubletten
    assert db.query(M.ChangelogEntry).filter_by(title="Von Hand").count() == 1
    versions = [e[0] for e in m.ENTRIES]
    assert versions[0] == "0.13.0" and {"0.10.0", "0.11.0", "0.12.0"} <= set(versions)
    assert all(e[4] in ("neu", "verbesserung", "fix") for e in m.ENTRIES)

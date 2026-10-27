"""Integrationstest gegen ein ECHTES PostgreSQL (uebersprungen, wenn TEST_PG_URL fehlt).

  TEST_PG_URL=postgresql+psycopg2://postgres@localhost:5432/afdtest pytest tests/test_postgres.py

Prueft, was SQLite nicht kann: Upserts, PG-spezifisches SQL in home/health/narratives.
Legt die Tabellen selbst an und loescht sie danach wieder -> NUR gegen eine Testdatenbank verwenden!
"""
import os
from datetime import datetime, timedelta, timezone

import pytest

PG = os.environ.get("TEST_PG_URL")
pytestmark = pytest.mark.skipif(not PG, reason="TEST_PG_URL nicht gesetzt")
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

FAKTENCHECKS_DDL = """
CREATE TABLE IF NOT EXISTS faktenchecks (
  id SERIAL PRIMARY KEY, titel TEXT, quelle TEXT, url TEXT UNIQUE, published_at TIMESTAMPTZ,
  summary TEXT, bewertung TEXT, keywords TEXT, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS post_faktenchecks (
  post_id UUID, faktencheck_id INTEGER, relevanz_score REAL, matched_at TIMESTAMPTZ,
  PRIMARY KEY (post_id, faktencheck_id));
"""


@pytest.fixture()
def db():
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker
    from app import models  # noqa: F401
    from app.db import Base
    eng = create_engine(PG)
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    with eng.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS post_faktenchecks, faktenchecks"))
        c.execute(text(FAKTENCHECKS_DDL))
    s = sessionmaker(bind=eng)()
    yield s
    s.close()
    Base.metadata.drop_all(eng)
    with eng.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS post_faktenchecks, faktenchecks"))


def test_stats_upsert(db):
    from app import stats as S
    from app.models import PageviewDaily as P
    c = S.Collector(secret="s")
    now = datetime.now(timezone.utc)
    for ip in ("1.1.1.1", "2.2.2.2"):
        c.record("/a", "web", ip=ip, ua="Firefox", now=now)
    assert c.flush(db) > 0
    c.record("/a", "web", ip="3.3.3.3", ua="Firefox", now=now)
    assert c.flush(db) > 0
    r = db.query(P).filter(P.path == "/a").one()
    assert (r.views, r.visitors) == (3, 3)        # Aufrufe addiert; Tages-Hashes bleiben im RAM -> 3 verschiedene Besucher


def test_health_and_narratives_with_faktenchecks_table(db):
    from sqlalchemy import text
    from app import health, models as m
    from app.pipeline import narratives as N
    now = datetime.now(timezone.utc)
    db.execute(text("INSERT INTO faktenchecks (titel, quelle, url, published_at, summary, bewertung) "
                    "VALUES ('Heizungsgesetz Faktencheck Hausbesitzer Waermepumpen Ersparnisse', 'correctiv', 'https://x/1', :n, 'Zehntausend Euro', 'falsch')"),
               {"n": now})
    db.add(m.MonitoredChannel(kind="telegram", handle="a", added_at=now - timedelta(days=100)))
    db.add(m.Post(source="telegram", source_id="1", channel_or_account="a", text="x" * 100, published_at=now - timedelta(hours=1),
                  content_hash="h1"))
    db.commit()
    rep = health.build_report(db)
    st = {s.key: s for s in rep.stages}
    assert st["faktenchecks"].status == health.OK and st["posts:telegram"].status == health.OK
    assert N.load_checks(db)[0]["quelle"] == "correctiv"
    health.run_check(db, notify=False)
    assert db.get(m.AppState, health.STATE_KEY) is not None       # Zustand per ORM gespeichert


def test_home_tiles_and_sitemap(db):
    from app.home import home_tiles
    from app.seo import collect_entries
    t = home_tiles(db)
    assert isinstance(t, dict)
    assert any(e.path == "/widerstand" for e in collect_entries(db))


def test_persist_items_umfeld_and_migration_columns(db):
    from app import umfeld
    from app.collectors.base import RawItem
    from app.models import MonitoredChannel, Post
    from app.pipeline.dedupe import persist_items
    now = datetime.now(timezone.utc)
    db.add(MonitoredChannel(kind="telegram", handle="medium1", category="umfeld"))
    db.commit()
    long = "AfD Migration Wahl " * 100
    items = [
        RawItem("telegram", "1", "medium1", None, long, None, now),                        # per Kanal-Lookup
        RawItem("rss", "2", "COMPACT", None, long, "https://compact-online.de/a", now, category="umfeld"),
        RawItem("telegram", "3", "partei_kanal", None, long, None, now),                   # normal
    ]
    assert persist_items(db, items) == 3
    assert persist_items(db, items) == 0                                                   # Hash ueber vollen Text -> Dedupe stabil
    rows = {p.source_id: p for p in db.query(Post)}
    assert rows["1"].category == "umfeld" and len(rows["1"].text) == umfeld.MAX_CHARS
    assert rows["2"].category == "umfeld" and len(rows["2"].text) == umfeld.MAX_CHARS
    assert rows["3"].category is None and len(rows["3"].text) == len(long)


def test_apply_channel_category_on_pg(db):
    from app import umfeld
    from app.models import MonitoredChannel, Post
    now = datetime.now(timezone.utc)
    ch = MonitoredChannel(kind="rss", handle="https://www.compact-online.de/feed/", category="umfeld")
    db.add(ch)
    for i, url in enumerate(("https://www.compact-online.de/a", "https://compact-online.de/b", "https://x.de/?compact-online.de/")):
        db.add(Post(source="rss", source_id=str(i), channel_or_account="c", text="t", url=url, published_at=now,
                    content_hash=f"h{i}"))
    db.commit()
    assert umfeld.apply_channel_category(db, ch) == 2
    ch.category = "partei"
    assert umfeld.apply_channel_category(db, ch) == 2

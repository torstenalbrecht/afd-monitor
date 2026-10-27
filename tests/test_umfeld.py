import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from app import umfeld as U

NOW = datetime.now(timezone.utc)


def test_helpers():
    assert U.clean_category("UMFELD") == "umfeld" and U.clean_category("quatsch") == "partei" and U.clean_category("") == "partei"
    assert U.feed_host("https://www.compact-online.de/feed/") == "compact-online.de"
    assert U.feed_host("https://feeds.feedburner.com/x") is None and U.feed_host("kaputt") is None
    assert len(U.truncate("a" * 5000)) == U.MAX_CHARS and U.truncate("kurz") == "kurz" and U.truncate(None) == ""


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


def post(m, k, source, ch, url, text="x" * 900, cat=None):
    return m.Post(source=source, source_id=str(k), channel_or_account=ch, text=text, url=url, published_at=NOW,
                  content_hash=f"h{k}", category=cat)


def test_apply_rss_marks_only_matching_host_and_can_revert(db):
    from app import models as m
    ch = m.MonitoredChannel(kind="rss", handle="https://www.compact-online.de/feed/", category="umfeld")
    db.add(ch)
    db.add_all([
        post(m, 1, "rss", "COMPACT", "https://www.compact-online.de/artikel-1/"),
        post(m, 2, "rss", "COMPACT", "https://compact-online.de/artikel-2/"),
        post(m, 3, "rss", "Anderer", "https://www.tagesschau.de/x"),
        post(m, 4, "rss", "Anderer", "https://evil.example/?u=compact-online.de/"),     # Host-Trick darf nicht matchen
        post(m, 5, "telegram", "compact-online.de", "https://t.me/x/1"),                   # andere Quelle
    ])
    db.commit()
    assert U.apply_channel_category(db, ch, dry_run=True) == 2
    assert db.query(m.Post).filter(m.Post.category == "umfeld").count() == 0            # Trockenlauf aendert nichts
    assert U.apply_channel_category(db, ch) == 2
    assert {p.source_id for p in db.query(m.Post).filter(m.Post.category == "umfeld")} == {"1", "2"}
    assert U.apply_channel_category(db, ch) == 0                                        # idempotent
    ch.category = "partei"
    assert U.apply_channel_category(db, ch) == 2                                        # zuruecknehmen
    assert db.query(m.Post).filter(m.Post.category == "umfeld").count() == 0


def test_apply_telegram_and_shorten(db):
    from app import models as m
    ch = m.MonitoredChannel(kind="telegram", handle="medium1", category="umfeld")
    db.add(ch)
    db.add_all([post(m, 1, "telegram", "medium1", None), post(m, 2, "telegram", "anderer", None)])
    db.commit()
    assert U.apply_channel_category(db, ch, shorten=True) == 1
    p1, p2 = db.query(m.Post).order_by(m.Post.source_id).all()
    assert p1.category == "umfeld" and len(p1.text) == U.MAX_CHARS
    assert p2.category is None and len(p2.text) == 900


def test_generic_host_is_not_marked(db):
    from app import models as m
    ch = m.MonitoredChannel(kind="rss", handle="https://news.google.com/rss/x", category="umfeld")
    db.add(ch); db.add(post(m, 1, "rss", "G", "https://news.google.com/a")); db.commit()
    assert U.apply_channel_category(db, ch) == 0


def test_category_lookup_only_active_umfeld(db):
    from app import models as m
    db.add_all([m.MonitoredChannel(kind="telegram", handle="a", category="umfeld"),
                m.MonitoredChannel(kind="telegram", handle="b", category="umfeld", active=False),
                m.MonitoredChannel(kind="telegram", handle="c")])
    db.commit()
    assert U.category_lookup(db) == {("telegram", "a"): "umfeld"}


def test_summary_prompt_marks_umfeld_channel(db):
    from app import models as m
    from app.pipeline.summarize import SYSTEM_PROMPT, _build_prompt
    a = post(m, 1, "rss", "COMPACT", None, "Text", cat="umfeld")
    b = post(m, 2, "telegram", "afd_kanal", None, "Text")
    a.published_at = b.published_at = NOW
    prompt = _build_prompt([a, b])
    assert "### rss:COMPACT [Umfeld-Medium]" in prompt and "### telegram:afd_kanal (" in prompt
    assert "Umfeld-Medium" in SYSTEM_PROMPT and "nie als Position der AfD" in SYSTEM_PROMPT


def test_rss_collector_sets_category(monkeypatch):
    from types import SimpleNamespace
    from app.collectors import rss_collector as R
    entry = SimpleNamespace(title="T", link="https://compact-online.de/a", summary="S", published_parsed=NOW.timetuple(),
                            get=lambda k, d=None: {"id": "1"}.get(k, d))
    parsed = SimpleNamespace(entries=[entry], feed={"title": "COMPACT"})
    monkeypatch.setattr(R.feedparser, "parse", lambda url: parsed)
    c = R.RSSCollector()
    monkeypatch.setattr(c, "_fetch", lambda url: b"")
    items = c._collect_feed("https://compact-online.de/feed", NOW - timedelta(days=1), None, "umfeld")
    assert items and items[0].category == "umfeld"
    assert c._collect_feed("https://x/feed", NOW - timedelta(days=1), None)[0].category is None


def test_narrative_flags_umfeld():
    from app.pipeline import narratives as N
    t = "Die Bundesregierung vernichtet mit dem Heizungsgesetz die Ersparnisse der Hausbesitzer, Wärmepumpen kosten Zehntausende Euro"
    items = [N.Item(str(k), t + " " * k, f"rss:c{k}", NOW + timedelta(minutes=k), None, "rss", "umfeld" if k == 0 else None)
             for k in range(3)]
    nv = N.select_narratives(N.cluster_items(items))[0]
    d = N.to_dict(nv, NOW + timedelta(hours=1))
    assert d["umfeld_channels"] == 1 and sum(s["umfeld"] for s in d["samples"]) == 1


def test_admin_routes_set_category_and_backfill(db, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker
    from app import main, models as m
    monkeypatch.setattr(main, "SessionLocal", sessionmaker(bind=db.get_bind()))
    monkeypatch.setattr(main, "ADMIN_SECRET", "")
    db.add(post(m, 1, "rss", "COMPACT", "https://www.compact-online.de/a/")); db.commit()
    c = TestClient(main.app)
    r = c.post("/admin/channels/add", data={"kind": "rss", "handle": "https://www.compact-online.de/feed/",
                                            "category": "umfeld"}, follow_redirects=False)
    assert r.status_code == 303
    ch = db.query(m.MonitoredChannel).one()
    assert ch.category == "umfeld"
    assert db.query(m.Post).one().category == "umfeld"                                 # bestehende Posts rueckwirkend markiert
    assert "Umfeld-Medium" in c.get("/admin/channels").text
    c.post(f"/admin/channels/{ch.id}/edit", data={"category": "partei", "bundesland": "", "note": ""})
    db.expire_all()
    assert db.query(m.Post).one().category is None
    c.post(f"/admin/channels/{ch.id}/edit", data={"category": "unsinn", "bundesland": "", "note": ""})
    db.expire_all()
    assert db.query(m.MonitoredChannel).one().category == "partei"                     # ungueltiger Wert -> Standard

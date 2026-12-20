import os
from datetime import date, datetime, timedelta, timezone

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import pytest
from fastapi.testclient import TestClient

NOW = datetime.now(timezone.utc)


@pytest.fixture()
def env(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    import app.db
    from app import landing, main, models as m, stats_public
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    S = sessionmaker(bind=eng)
    monkeypatch.setattr(main, "SessionLocal", S)
    monkeypatch.setattr(app.db, "SessionLocal", S)
    monkeypatch.setattr(main, "ADMIN_SECRET", "")
    stats_public._cache.clear()
    monday = NOW.date() - timedelta(days=NOW.date().weekday() + 7)
    with S() as db:
        for i in range(12):
            db.add(m.Post(source="telegram", source_id=str(i), channel_or_account="afdsachsen", text=f"<b>Text</b> {i} Migration",
                          bundesland="SN", matched_keywords="migration,grenze" if i % 2 else "migration",
                          published_at=datetime(monday.year, monday.month, monday.day, 10, tzinfo=timezone.utc) + timedelta(hours=i * 5),
                          content_hash=f"h{i}", url=f"https://t.me/afdsachsen/{i}"))
        db.add(m.CoordinationCluster(content_hash="c", first_seen_at=datetime(monday.year, monday.month, monday.day, 12, tzinfo=timezone.utc),
                                     last_seen_at=NOW, post_count=4, source_count=3, sample_text="Gleicher Text überall", is_alert=True))
        db.add(m.DailySummary(summary_date=monday, bundesland=None, post_count=12, summary_text="x"))
        db.commit()
    return TestClient(main.app), S, monday


def test_footer_and_presse(env):
    c, _, _ = env
    r = c.get("/presse")
    assert r.status_code == 200 and "Unabhängiges Projekt." in r.text and "Zitieren" in r.text
    assert 'href="/presse"' in r.text and "og/default.png" in r.text


def test_og_images(env):
    c, _, monday = env
    for path in ("/og/default.png", "/og/statistik.png", f"/og/summary/{monday.isoformat()}.png",
                 "/og/bundesland/sachsen.png", "/og/thema/migration.png"):
        r = c.get(path)
        assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n", path
    assert c.get("/og/blog/gibt-es-nicht.png").status_code == 404
    assert c.get("/og/bundesland/atlantis.png").status_code == 404
    page = c.get(f"/summaries/{monday.isoformat()}").text
    assert f"/og/summary/{monday.isoformat()}.png" in page


def test_landing_pages_and_sitemap(env):
    c, _, _ = env
    r = c.get("/bundesland/sachsen")
    assert r.status_code == 200 and "AfD in Sachsen" in r.text and "afdsachsen" in r.text and "<b>Text</b>" not in r.text
    assert c.get("/bundesland/atlantis").status_code == 404
    t = c.get("/thema/migration")
    assert t.status_code == 200 and "Thema: migration" in t.text and "/bundesland/sachsen" in t.text
    assert c.get("/thema/gibtsnicht").status_code == 404
    assert "/thema/migration" in c.get("/thema").text and "/bundesland/thueringen" in c.get("/bundesland").text
    sm = c.get("/sitemap.xml").text
    assert "/bundesland/sachsen" in sm and "/thema/migration" in sm


def test_campaign_ref_counted_without_cookie():
    from app import stats
    col = stats.Collector(secret="t")
    col.record("/blog", "web", ip="1.2.3.4", ua="Mozilla", ref="newsletter")
    col.record("/blog", "web", ip="1.2.3.4", ua="Mozilla", ref="<script>")      # ungueltig -> ignoriert
    assert [k[1] for k in col._refs] == ["ref:newsletter"]


def test_weekly_report_and_newsletter(env, monkeypatch):
    c, S, monday = env
    from app.blog import weekly
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "blog_publisher", "")
    with S() as db:
        assert weekly.run(db, monday)["status"] == "aus"                      # ohne Publisher (Timer-Aufruf) nichts
        res = weekly.run(db, monday, publisher="monitor")                      # so ruft der Admin-Knopf auf
        assert weekly.run(db, monday, publisher="monitor")["status"] == "uebersprungen"
    assert res["status"] == "draft" and "12 Beiträge" in res["titel"] and "migration" in res["titel"]
    assert "3 Kanäle, 4 Beiträge" in res["text"] and "ohne KI" in res["text"]
    slug = f"{monday.isoformat()}-afd-monitor-wochenbericht"
    assert c.get(f"/admin/blog/{slug}").status_code == 200
    assert c.get(f"/blog/{slug}", follow_redirects=False).headers["location"] == f"/summaries/{monday.isoformat()}"
    nl = c.get(f"/admin/blog/{slug}/newsletter").text
    assert "ref=newsletter" in nl and "<script" not in nl and "style=" in nl and "/blog/" not in nl
    assert "Mehr auf" in c.get(f"/admin/blog/{slug}/newsletter?format=txt").text

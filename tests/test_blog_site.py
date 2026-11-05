import os
from datetime import date

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import main, models  # noqa: F401
    from app.db import Base
    import app.db
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    S = sessionmaker(bind=eng)
    monkeypatch.setattr(main, "SessionLocal", S)
    monkeypatch.setattr(app.db, "SessionLocal", S)
    monkeypatch.setattr(main, "ADMIN_SECRET", "")
    return TestClient(main.app), S


def test_publisher_monitor_writes_draft_and_admin_publishes(env, monkeypatch):
    c, S = env
    from app.blog import publishers as P
    post = {"title": "Tagesbericht <b>13.10.</b>", "excerpt": "Kurz", "day": date(2026, 10, 13),
            "body_md": "## Die Fakten\n\nText mit <script>alert(1)</script> und [Link](javascript:x).", "kind": "tagesbericht"}
    out = P.publish_all("monitor", post, "draft")[0][0]
    assert "/blog/2026-10-13-afd-monitor-tagesbericht" in out and "Entwurf" in out
    assert c.get("/blog/2026-10-13-afd-monitor-tagesbericht").status_code == 404      # Entwurf nicht oeffentlich
    assert "Noch keine" in c.get("/blog").text
    prev = c.get("/admin/blog/2026-10-13-afd-monitor-tagesbericht")
    assert prev.status_code == 200 and "noindex" in prev.text
    assert c.post("/admin/blog/2026-10-13-afd-monitor-tagesbericht/publish", follow_redirects=False).status_code == 303
    r = c.get("/blog/2026-10-13-afd-monitor-tagesbericht")
    assert r.status_code == 200 and "<script>alert" not in r.text and "javascript:x" not in r.text
    assert "<b>13.10.</b>" not in r.text                                              # Titel ohne HTML
    lst = c.get("/blog").text
    assert "2026-10-13-afd-monitor-tagesbericht" in lst and 'href="/blog"' in lst      # Nav-Link
    feed = c.get("/blog/feed.xml")
    assert feed.status_code == 200 and "<item>" in feed.text and "afd-monitor-tagesbericht" in feed.text
    assert "/blog/2026-10-13-afd-monitor-tagesbericht" in c.get("/sitemap.xml").text
    # spaeterer Entwurf mit gleichem Slug stuft einen veroeffentlichten Beitrag nicht zurueck
    P.publish_all("monitor", post, "draft")
    assert c.get("/blog/2026-10-13-afd-monitor-tagesbericht").status_code == 200


def test_satire_filter_and_import(env, tmp_path):
    c, S = env
    from app.blog import store
    f = tmp_path / "2026-10-22-afd-monitor-gehackte-mails.md"
    f.write_text("---\ntitle: Warum wir die Mails nicht auswerten\ndate: 2026-10-22\ntags: [afd-monitor, in-eigener-sache]\n"
                 "excerpt: Stellungnahme\n---\n\nText.\n", encoding="utf-8")
    (tmp_path / "privat.md").write_text("---\ntitle: Urlaub\ndate: 2026-09-01\ntags: [rad]\n---\nx", encoding="utf-8")
    with S() as db:
        assert store.import_file(db, tmp_path / "privat.md", "afd-monitor") is None          # ohne Tag nicht uebernommen
        row = store.import_file(db, f, "afd-monitor", publish=True)
        assert row.kind == "beitrag" and row.status == "published"
        store.upsert(db, slug="2026-10-23-afd-monitor-satire", title="Satire: X", body_md="y", day=date(2026, 10, 23),
                     kind="satire", tags=["afd-monitor", "satire"], status="published")
    assert "Satire: X" in c.get("/blog?art=satire").text and "Warum wir" not in c.get("/blog?art=satire").text
    assert "Warum wir" in c.get("/blog?tag=in-eigener-sache").text


def test_admin_blog_requires_login(env, monkeypatch):
    c, _ = env
    from app import main
    monkeypatch.setattr(main, "ADMIN_SECRET", "geheim")
    assert c.get("/admin/blog").status_code == 401
    assert c.post("/admin/blog/x/publish").status_code == 401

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


def test_publisher_monitor_writes_draft_and_admin_releases(env, monkeypatch):
    c, S = env
    from app.blog import publishers as P
    from app.models import BlogPost
    post = {"title": "Tagesbericht <b>13.10.</b>", "excerpt": "Kurz", "day": date(2026, 10, 13),
            "body_md": "## Die Fakten\n\nText mit <script>alert(1)</script> und [Link](javascript:x).", "kind": "tagesbericht"}
    out = P.publish_all("monitor", post, "draft")[0][0]
    assert "/admin/redaktion/blog/2026-10-13-afd-monitor-tagesbericht" in out and "Entwurf" in out
    prev = c.get("/admin/blog/2026-10-13-afd-monitor-tagesbericht")
    assert prev.status_code == 200 and "noindex" in prev.text
    assert "<script>alert" not in prev.text and "javascript:x" not in prev.text and "<b>13.10.</b>" not in prev.text
    assert c.post("/admin/blog/2026-10-13-afd-monitor-tagesbericht/publish", follow_redirects=False).status_code == 303
    with S() as db:
        assert db.query(BlogPost).one().status == "published"
    # spaeterer Entwurf mit gleichem Slug stuft einen freigegebenen Bericht nicht zurueck
    P.publish_all("monitor", post, "draft")
    with S() as db:
        assert db.query(BlogPost).one().status == "published"


def test_public_blog_is_gone(env):
    c, S = env
    from app.blog import store
    with S() as db:
        store.upsert(db, slug="2026-10-13-afd-monitor-tagesbericht", title="Tagesbericht", body_md="x",
                     day=date(2026, 10, 13), kind="tagesbericht", tags=["afd-monitor"], status="published")
    r = c.get("/blog", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/"
    r = c.get("/blog/2026-10-13-afd-monitor-tagesbericht", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/summaries/2026-10-13"
    r = c.get("/blog/2026-10-22-afd-monitor-gehackte-mails", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/in-eigener-sache"
    assert c.get("/blog/feed.xml").status_code == 410
    assert c.get("/og/blog/2026-10-13-afd-monitor-tagesbericht.png").status_code == 404
    assert "/blog" not in c.get("/sitemap.xml").text
    page = c.get("/methodik").text
    assert 'href="/blog' not in page and ">Blog</a>" not in page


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
        satire, _ = store.published(db, 1, kind="satire")
        assert [p.title for p in satire] == ["Satire: X"]
        eigen, _ = store.published(db, 1, tag="in-eigener-sache")
        assert [p.title for p in eigen] == ["Warum wir die Mails nicht auswerten"]


def test_admin_blog_requires_login(env, monkeypatch):
    c, _ = env
    from app import main
    monkeypatch.setattr(main, "ADMIN_SECRET", "geheim")
    assert c.get("/admin/blog").status_code == 401
    assert c.post("/admin/blog/x/publish").status_code == 401

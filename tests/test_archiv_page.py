"""Oeffentliche Archivseite: Zahlen, Filter, nur feste archive.org-Links."""
from datetime import datetime

from fastapi import FastAPI
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import archiv_page as A


def _env(tmp_path, monkeypatch):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE posts (id TEXT PRIMARY KEY, source TEXT, channel_or_account TEXT, text TEXT, published_at TIMESTAMP)"))
        c.execute(text("""CREATE TABLE post_archives (id TEXT PRIMARY KEY, post_id TEXT, archived_at TIMESTAMP, original_url TEXT,
                          archive_org_url TEXT, wayback_job TEXT, screenshot_path TEXT, is_deleted BOOLEAN, deletion_detected_at TIMESTAMP)"""))
        rows = [("1", "telegram", "afdkanal", "Beitrag eins", "https://web.archive.org/web/20261210120000/https://t.me/a/1", None, 0),
                ("2", "telegram", "afdkanal", "Beitrag zwei", None, "spn2-x", 0),
                ("3", "rss", "AfD_Bayern", "Beitrag drei", "https://web.archive.org/web/*/https://x.com/a", None, 1)]
        for i, src, ch, tx, wb, job, dele in rows:
            c.execute(text("INSERT INTO posts VALUES (:i, :s, :c, :t, :p)"), dict(i=i, s=src, c=ch, t=tx, p=datetime(2026, 12, 10, 9)))
            c.execute(text("INSERT INTO post_archives VALUES (:i, :i, :a, :u, :w, :j, :sh, :d, :dd)"),
                      dict(i=i, a=datetime(2026, 12, 10, 10), u=f"https://t.me/a/{i}", w=wb, j=job, sh="/x.png", d=dele,
                           dd=datetime(2026, 12, 11) if dele else None))
    monkeypatch.setattr(A._db, "SessionLocal", sessionmaker(bind=eng))
    (tmp_path / "base.html").write_text("{% block content %}{% endblock %}")
    (tmp_path / "archiv.html").write_text((__import__("pathlib").Path(A.__file__).parent / "templates" / "archiv.html").read_text())
    t = Jinja2Templates(directory=str(tmp_path))
    t.env.filters["plain"] = lambda s: s
    t.env.filters["safe_href"] = lambda s: s
    app = FastAPI(); app.include_router(A.init(t))
    return TestClient(app)


def test_seite_und_zahlen(tmp_path, monkeypatch):
    c = _env(tmp_path, monkeypatch)
    html = c.get("/archiv").text
    assert "Beitrag eins" in html and "Beitrag drei" in html
    assert "https://web.archive.org/web/20261210120000/https://t.me/a/1" in html
    assert "web/*/" not in html                                  # Sammel-Links werden nicht gezeigt
    assert "wird erstellt" in html and "Gelöscht festgestellt am 11.12.2026" in html


def test_filter(tmp_path, monkeypatch):
    c = _env(tmp_path, monkeypatch)
    h = c.get("/archiv?filter=deleted").text
    assert "Beitrag drei" in h and "Beitrag eins" not in h
    h = c.get("/archiv?filter=wayback").text
    assert "Beitrag eins" in h and "Beitrag zwei" not in h
    h = c.get("/archiv?quelle=rss").text
    assert "Beitrag drei" in h and "Beitrag eins" not in h
    assert c.get("/archiv?quelle=x;drop").status_code == 200     # ungueltige Quelle wird ignoriert
    assert c.get("/archiv?filter=kaputt&page=-3").status_code == 200


def test_snapshot():
    assert A.snapshot("https://web.archive.org/web/20261210120000/https://t.me/a/1")
    assert A.snapshot("https://web.archive.org/web/*/x") is None and A.snapshot(None) is None
    assert A.source_label("landtag_by") == "Landtag BY"

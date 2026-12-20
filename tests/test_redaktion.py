"""Redaktion: Presseschau-Entwuerfe sind oeffentlich unsichtbar, Freigabe von Hand, Berichte per Knopf, Social nur von Hand."""
import os
from datetime import date, timedelta

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("ADMIN_ALLOW_OPEN", "1")

TAG = date.today() - timedelta(days=1)


@pytest.fixture()
def env(monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import main, models  # noqa: F401
    from app import redaktion as R
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    S = sessionmaker(bind=eng)
    monkeypatch.setattr(main, "SessionLocal", S)
    monkeypatch.setattr(R, "_session", S)
    return TestClient(main.app), S


def _draft(S, bundesland=None, text="Entwurf: 12 Beiträge zur Migration.", **kw):
    from app import models as m
    with S() as db:
        s = m.DailySummary(summary_date=TAG, bundesland=bundesland, post_count=12, total_count=40,
                           summary_text=text, entwurf=True, **kw)
        db.add(s)
        db.commit()
        return str(s.id)


def test_draft_is_invisible_everywhere(env):
    c, S = env
    _draft(S)
    assert c.get(f"/summaries/{TAG.isoformat()}").status_code == 404
    assert c.get("/api/v1/summaries").json()["total"] == 0
    assert "Entwurf: 12" not in c.get("/feed/presseschau.rss").text
    assert "Entwurf: 12" not in c.get("/").text
    from app import models as m
    from sqlalchemy import select
    with S() as db:
        assert db.scalars(select(m.DailySummary)).first() is None                                   # Filter greift
        assert db.scalars(select(m.DailySummary).execution_options(entwuerfe=True)).first() is not None


def test_publish_after_edit_without_ki_hint(env):
    c, S = env
    sid = _draft(S)
    page = c.get("/admin/redaktion").text
    assert "Entwurf" in page and f"/admin/redaktion/presseschau/{sid}" in page
    assert "Entwurf: 12" in c.get(f"/admin/redaktion/presseschau/{sid}").text
    r = c.post(f"/admin/redaktion/presseschau/{sid}", data={"aktion": "veroeffentlichen", "text": "Geprüft: 12 Beiträge."},
               follow_redirects=False)
    assert r.status_code == 303
    pub = c.get(f"/summaries/{TAG.isoformat()}")
    assert pub.status_code == 200 and "Geprüft: 12" in pub.text and "KI-generierter Inhalt" not in pub.text
    assert c.get("/api/v1/summaries").json()["total"] == 1
    c.post(f"/admin/redaktion/presseschau/{sid}", data={"aktion": "zurueckziehen", "text": ""})
    assert c.get(f"/summaries/{TAG.isoformat()}").status_code == 404


def test_legacy_summary_keeps_ki_hint(env):
    c, S = env
    from app import models as m
    with S() as db:
        db.add(m.DailySummary(summary_date=TAG, bundesland=None, post_count=1, summary_text="Alt", ki_hinweis=True))
        db.commit()
    assert "KI-generierter Inhalt" in c.get(f"/summaries/{TAG.isoformat()}").text


def test_bulk_laender_publish_keeps_ki_hint_and_skips_bund(env):
    c, S = env
    _draft(S)                                    # Bund bleibt Entwurf
    _draft(S, bundesland="SN", text="Sachsen-Entwurf")
    c.post(f"/admin/redaktion/presseschau-tag/{TAG.isoformat()}")
    sn = c.get(f"/summaries/{TAG.isoformat()}?bundesland=SN")
    assert sn.status_code == 200 and "KI-generierter Inhalt" in sn.text
    assert c.get(f"/summaries/{TAG.isoformat()}").status_code == 404


def test_blog_edit_and_release(env):
    c, S = env
    from app.blog import store
    with S() as db:
        store.upsert(db, slug=f"{TAG.isoformat()}-afd-monitor-tagesbericht", title="Entwurfstitel", body_md="## Text\n\nalt",
                     day=TAG, kind="tagesbericht", tags=["afd-monitor"], status="draft")
    slug = f"{TAG.isoformat()}-afd-monitor-tagesbericht"
    page = c.get(f"/admin/redaktion/blog/{slug}").text
    assert "Entwurfstitel" in page and "/newsletter/send" not in page          # Versand erst nach Freigabe
    c.post(f"/admin/redaktion/blog/{slug}", data={"aktion": "veroeffentlichen", "title": "Neuer Titel",
                                                  "excerpt": "Kurz", "body": "## Text\n\nneu"})
    page = c.get(f"/admin/redaktion/blog/{slug}").text
    assert "Neuer Titel" in page and "freigegeben" in page and f"/admin/blog/{slug}/newsletter/send" in page
    assert c.get(f"/blog/{slug}", follow_redirects=False).status_code == 301   # kein oeffentlicher Blog
    with S() as db:
        assert store.by_slug(db, slug).status == "published"


def test_generate_by_button_runs_in_background(env, monkeypatch):
    c, S = env
    from app import redaktion as R
    from app.blog import daily_blog, weekly
    calls = []

    def fake_daily(db, day, force=False, satire=False, publisher=None):
        calls.append(("daily", day, force, satire, publisher))
        return {"status": "draft", "titel": "Satire: Test", "probleme": ["Zahl 7 nicht in den Fakten"],
                "ziel": f"https://afd-monitor.de/admin/redaktion/blog/{day.isoformat()}-afd-monitor-satire (Entwurf)"}

    def fake_weekly(db, monday, force=False, publisher=None):
        calls.append(("weekly", monday, force, publisher))
        return {"status": "uebersprungen", "hinweis": "Wochenbericht existiert schon"}

    monkeypatch.setattr(daily_blog, "run", fake_daily)
    monkeypatch.setattr(weekly, "run", fake_weekly)
    gestartet = []
    monkeypatch.setattr(R, "_starten", lambda *a: gestartet.append(a))           # Thread erst einmal nicht starten

    r = c.post("/admin/redaktion/erzeugen", data={"art": "satire", "datum": TAG.isoformat(), "neu": "1"},
               follow_redirects=False)
    assert r.status_code == 303 and "gestartet" in r.headers["location"]
    page = c.get("/admin/redaktion").text
    assert "wird erzeugt" in page and 'http-equiv="refresh"' in page
    r = c.post("/admin/redaktion/erzeugen", data={"art": "tagesbericht", "datum": TAG.isoformat()}, follow_redirects=False)
    assert "laeuft" in r.headers["location"] and len(gestartet) == 1           # nie zwei Laeufe gleichzeitig

    R._erzeugen(*gestartet[0])                                                 # was der Thread tun wuerde
    assert calls == [("daily", TAG, True, True, "monitor")]
    page = c.get("/admin/redaktion").text
    assert "ist als Entwurf da" in page and f"/admin/redaktion/blog/{TAG.isoformat()}-afd-monitor-satire" in page
    assert "Zahl 7 nicht in den Fakten" in page and 'http-equiv="refresh"' not in page

    # Wochenbericht: beliebiger Tag -> Montag der Woche; Hinweis bei "uebersprungen"
    gestartet.clear()
    mittwoch = date(2026, 11, 18)
    c.post("/admin/redaktion/erzeugen", data={"art": "wochenbericht", "datum": mittwoch.isoformat()})
    R._erzeugen(*gestartet[0])
    assert calls[-1] == ("weekly", date(2026, 11, 16), False, "monitor")
    assert "neu erzeugen" in c.get("/admin/redaktion").text

    # heute oder Zukunft geht fuer Tagesberichte nicht, kaputtes Datum auch nicht
    for d in (date.today().isoformat(), "kaputt"):
        r = c.post("/admin/redaktion/erzeugen", data={"art": "tagesbericht", "datum": d}, follow_redirects=False)
        assert "msg=datum" in r.headers["location"]
    assert c.post("/admin/redaktion/erzeugen", data={"art": "blog"}).status_code == 400


def test_generate_error_is_shown(env, monkeypatch):
    c, S = env
    from app import redaktion as R
    from app.blog import daily_blog

    def kaputt(*a, **k):
        raise RuntimeError("Modell nicht erreichbar")
    monkeypatch.setattr(daily_blog, "run", kaputt)
    monkeypatch.setattr(R, "_starten", lambda *a: R._erzeugen(*a))           # synchron
    c.post("/admin/redaktion/erzeugen", data={"art": "tagesbericht", "datum": TAG.isoformat()})
    page = c.get("/admin/redaktion").text
    assert "Modell nicht erreichbar" in page and "fehler" in page


def test_social_only_from_published_and_only_by_hand(env, monkeypatch):
    c, S = env
    sid = _draft(S)
    assert "Noch keine veröffentlichte" in c.get("/admin/redaktion/social").text
    c.post(f"/admin/redaktion/presseschau/{sid}", data={"aktion": "veroeffentlichen", "text": "Geprüfter Text."})
    from app import social_post as sp
    page = c.get("/admin/redaktion/social").text
    assert "Presseschau " + TAG.strftime("%d.%m.%Y") in page and "KI-Text" not in page and "Art. 50" not in page
    sent = []
    monkeypatch.setitem(sp.POSTERS, "mastodon", lambda text, img, alt, s: sent.append(text) or (True, "ok"))
    monkeypatch.setattr("app.social_state.configured", lambda s: {"mastodon": True, "bluesky": False})
    r = c.post("/admin/redaktion/social", data={"datum": TAG.isoformat(), "plattform": ["mastodon", "bluesky"],
                                                "text_mastodon": "Mein Post", "text_bluesky": "x", "alt": ""})
    assert r.status_code == 200 and sent == ["Mein Post"]                 # Bluesky nicht eingerichtet -> nicht gepostet
    from app import social_state
    with S() as db:
        assert "mastodon" in social_state.load_state(db, TAG)


def test_build_text_has_no_ki_label_and_fits():
    from types import SimpleNamespace
    from app import social_post as sp
    s = SimpleNamespace(summary_date=TAG, summary_text="## Überblick\n\n**Migration** dominiert. " * 40)
    for lim in sp.LIMITS.values():
        t = sp.build_text(s, lim)
        assert len(t) <= lim and "KI" not in t and "**" not in t and "/summaries/" in t

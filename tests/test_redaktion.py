"""Redaktion: Presseschau-Entwuerfe sind oeffentlich unsichtbar, Freigabe von Hand, Blog bearbeiten, Social nur von Hand."""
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


def test_blog_edit_and_publish(env):
    c, S = env
    from app.blog import store
    with S() as db:
        store.upsert(db, slug=f"{TAG.isoformat()}-afd-monitor-tagesbericht", title="Entwurfstitel", body_md="## Text\n\nalt",
                     day=TAG, kind="tagesbericht", tags=["afd-monitor"], status="draft")
    slug = f"{TAG.isoformat()}-afd-monitor-tagesbericht"
    assert c.get(f"/blog/{slug}").status_code == 404
    assert "Entwurfstitel" in c.get(f"/admin/redaktion/blog/{slug}").text
    c.post(f"/admin/redaktion/blog/{slug}", data={"aktion": "veroeffentlichen", "title": "Neuer Titel",
                                                  "excerpt": "Kurz", "body": "## Text\n\nneu"})
    r = c.get(f"/blog/{slug}")
    assert r.status_code == 200 and "Neuer Titel" in r.text and "neu" in r.text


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

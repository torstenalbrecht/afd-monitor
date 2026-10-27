import os
from datetime import datetime, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from app import seed_x_channels as S
from app.pipeline import reactions as R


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


def test_clean_handle():
    assert S.clean_handle("@Alice_Weidel") == "Alice_Weidel"
    assert S.clean_handle("https://x.com/AfD?lang=de") == "AfD"
    assert S.clean_handle("twitter.com/foo") is None or S.clean_handle("twitter.com/foo") == "foo"
    assert S.clean_handle("zu langer handle mit leerzeichen") is None
    assert S.clean_handle("") is None and S.clean_handle(None) is None


def test_valid_instance_catches_glued_env_line():
    assert R.valid_instance("https://nitter.poast.org") and R.valid_instance("http://localhost:8080/")
    assert not R.valid_instance("https://xitter.example.comADMIN_SECRET=abc")
    assert not R.valid_instance("") and not R.valid_instance("nitter.example.com")


def test_seed_dry_run_apply_skips_existing_and_invalid(db):
    from app import models as m
    db.add_all([
        m.Person(name="A", slug="a", twitter_handle="@alpha", bundesland="BY"),
        m.Person(name="B", slug="b", twitter_handle="beta"),
        m.Person(name="C", slug="c", twitter_handle="kaputt handle!!"),
        m.Person(name="D", slug="d", twitter_handle=None),
        m.Person(name="E", slug="e", twitter_handle="gone", active=False),
        m.MonitoredChannel(kind="rss", handle="https://anderer.example/Beta/rss"),
    ])
    db.commit()
    rep = S.seed(db, "https://nitter.example.com")
    text = "\n".join(rep)
    assert "NEU           A: https://nitter.example.com/alpha/rss" in text
    assert "VORHANDEN     B" in text and "UEBERSPRUNGEN C" in text and "gone" not in text
    assert db.query(m.MonitoredChannel).count() == 1                      # Trockenlauf schreibt nichts
    S.seed(db, "https://nitter.example.com", apply=True)
    ch = db.query(m.MonitoredChannel).filter(m.MonitoredChannel.handle.like("%alpha%")).one()
    assert ch.kind == "rss" and ch.bundesland == "BY" and ch.category == "partei"
    S.seed(db, "https://nitter.example.com", apply=True)                   # idempotent
    assert db.query(m.MonitoredChannel).count() == 2


def test_seed_rejects_bad_instance(db):
    rep = S.seed(db, "https://x.comADMIN_SECRET=1234567")[0]
    assert rep.startswith("ABBRUCH") and "1234567" not in rep and "SECRET" not in rep


def test_own_instance_posts_count_as_x_posts(db, monkeypatch):
    from sqlalchemy import select
    from app import models as m
    monkeypatch.setattr(R, "_get_nitter_instances", lambda: ["https://xitter.example.org", "https://kaputt.example=1"])
    for k, url in enumerate(["https://xitter.example.org/user/status/1#m", "https://twitter.com/u/status/2",
                             "https://fremd.example/u/status/3", "https://kaputt.example=1/u/status/4"]):
        db.add(m.Post(source="rss", source_id=str(k), channel_or_account="x", text="t", url=url,
                      published_at=datetime.now(timezone.utc), content_hash=f"h{k}"))
    db.commit()
    urls = {u for (u,) in db.execute(select(m.Post.url).where(R.x_url_condition())).all()}
    assert urls == {"https://xitter.example.org/user/status/1#m", "https://twitter.com/u/status/2"}


def test_diagnose_warns_about_invalid_instance(db, monkeypatch):
    monkeypatch.setattr(R, "_get_nitter_instances", lambda: ["https://ok.example", "https://x.comADMIN_SECRET=geheim"])
    out = "\n".join(R.diagnose(db))
    assert "UNGUELTIGE Adresse" in out and "geheim" not in out and "SECRET" not in out


def test_link_hosts_setting_matches_public_nitter_name(db, monkeypatch):
    from sqlalchemy import select
    from app import models as m
    monkeypatch.setattr(R, "_get_nitter_instances", lambda: ["http://nitter:8080"])
    monkeypatch.setattr(R, "get_settings", lambda: type("S", (), {"nitter_link_host_list": ["xitter.example.org"]})())
    for k, url in enumerate(["https://xitter.example.org/u/status/1#m", "http://nitter:8080/u/status/2", "https://fremd.example/u/status/3"]):
        db.add(m.Post(source="rss", source_id=str(k), channel_or_account="x", text="t", url=url,
                      published_at=datetime.now(timezone.utc), content_hash=f"h{k}"))
    db.commit()
    urls = {u for (u,) in db.execute(select(m.Post.url).where(R.x_url_condition())).all()}
    assert urls == {"https://xitter.example.org/u/status/1#m"}


def test_link_host_list_parsing():
    from app.config import Settings
    s = Settings(_env_file=None, nitter_link_hosts="Xitter.Example.org, kaputt host ,nitter:8080")
    assert s.nitter_link_host_list == ["xitter.example.org", "nitter:8080"]

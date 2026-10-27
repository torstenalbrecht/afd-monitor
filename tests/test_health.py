import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from app import health as H

NOW = datetime(2026, 9, 30, 12, 0, tzinfo=timezone.utc)


def ago(**kw):
    return NOW - timedelta(**kw)


def test_age_status():
    assert H.age_status(None, NOW, 6, 24) == H.UNKNOWN
    assert H.age_status(ago(hours=1), NOW, 6, 24) == H.OK
    assert H.age_status(ago(hours=7), NOW, 6, 24) == H.WARN
    assert H.age_status(ago(hours=25), NOW, 6, 24) == H.STALE
    assert H.age_status(datetime(2026, 9, 30, 11), NOW, 6, 24) == H.OK          # naive Zeit wird als UTC gelesen


def test_humanize():
    assert H.humanize(None, NOW) == "nie"
    assert H.humanize(ago(minutes=5), NOW) == "vor 5 Min."
    assert H.humanize(ago(hours=5), NOW) == "vor 5 Std."
    assert H.humanize(ago(days=3), NOW) == "vor 3 Tagen"


def test_silence_respects_channel_rhythm():
    daily = [24.0] * 10
    monthly = [24 * 30.0] * 10
    assert H.silence_status(ago(days=3), daily, NOW) == H.OK
    assert H.silence_status(ago(days=8), daily, NOW) == H.WARN        # Mindestgrenze 7 Tage
    assert H.silence_status(ago(days=22), daily, NOW) == H.STALE
    assert H.silence_status(ago(days=40), monthly, NOW) == H.OK       # Seltenposter: kein Fehlalarm (5 x 30 d)
    assert H.silence_status(ago(days=10), [], NOW) == H.WARN          # zu wenig Historie: nur Mindestgrenzen
    assert H.silence_status(ago(days=10), [], NOW) != H.STALE


def test_silence_never_posted():
    assert H.silence_status(None, [], NOW, added_at=ago(days=2)) == H.OK          # Schonfrist
    assert H.silence_status(None, [], NOW, added_at=ago(days=30)) == H.STALE
    assert H.silence_status(None, [], NOW, added_at=None) == H.UNKNOWN


def test_decide_notification_flow():
    k, st = H.decide_notification([], {}, NOW)
    assert k is None
    k, st = H.decide_notification(["stage:summary:stale"], st, NOW)
    assert k == "new"
    k, st2 = H.decide_notification(["stage:summary:stale"], st, NOW + timedelta(hours=2))
    assert k is None                                                      # unveraendert: Ruhe
    k, st3 = H.decide_notification(["stage:summary:stale"], st2, NOW + timedelta(hours=25))
    assert k == "remind"
    k, st4 = H.decide_notification(["stage:summary:stale", "stage:faktenchecks:warn"], st3, NOW + timedelta(hours=26))
    assert k == "new"                                                     # zusaetzliches Problem
    k, st5 = H.decide_notification([], st4, NOW + timedelta(hours=27))
    assert k == "resolved" and st5["keys"] == []
    k, _ = H.decide_notification([], st5, NOW + timedelta(hours=28))
    assert k is None


@pytest.fixture()
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import models as m
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def P(m, k, source, ch, **kw):
    t = kw.pop("published_at")
    return m.Post(source=source, source_id=str(k), channel_or_account=ch, text="x" * 100, published_at=t,
                  collected_at=kw.pop("collected_at", t), content_hash=f"h{source}{ch}{k}")


def test_report_detects_dead_pipeline_and_silent_channels(db):
    from app import models as m
    db.add_all([
        m.MonitoredChannel(kind="telegram", handle="aktiv", added_at=ago(days=100)),
        m.MonitoredChannel(kind="telegram", handle="still", added_at=ago(days=100)),
        m.MonitoredChannel(kind="telegram", handle="neu", added_at=ago(days=2)),
        m.MonitoredChannel(kind="rss", handle="https://feed.example/rss"),
        m.MonitoredChannel(kind="telegram", handle="aus", active=False, added_at=ago(days=100)),
    ])
    k = 0
    for h in range(0, 48, 6):                         # 'aktiv' postet alle 6 h
        k += 1; db.add(P(m, k, "telegram", "aktiv", published_at=ago(hours=h + 1)))
    for d in range(30, 60, 3):                        # 'still' zuletzt vor 30 Tagen, sonst regelmaessig
        k += 1; db.add(P(m, k, "telegram", "still", published_at=ago(days=d)))
    k += 1; db.add(P(m, k, "rss", "Feed-Titel", published_at=ago(hours=80), collected_at=ago(hours=80)))   # RSS laeuft nicht mehr
    db.commit()
    rep = H.build_report(db, NOW)
    st = {s.key: s for s in rep.stages}
    assert st["posts:telegram"].status == H.OK
    assert st["posts:rss"].status == H.STALE and st["posts:tiktok"].status == H.UNKNOWN
    assert st["summary"].status == H.UNKNOWN
    ch = {c.handle: c for c in rep.channels}
    assert ch["aktiv"].status == H.OK and ch["neu"].status == H.OK
    assert ch["still"].status == H.STALE and ch["still"].cause == ""
    assert "aus" not in ch                              # deaktivierte Kanaele werden nicht geprueft
    assert rep.unchecked == {"rss": 1}
    assert "stage:posts:rss:stale" in rep.problems and "chan:silent" in rep.problems


def test_pipeline_outage_is_not_blamed_on_channels(db):
    from app import models as m
    db.add(m.MonitoredChannel(kind="telegram", handle="a", added_at=ago(days=100)))
    db.add(P(m, 1, "telegram", "a", published_at=ago(days=30), collected_at=ago(days=30)))
    db.commit()
    rep = H.build_report(db, NOW)
    assert {s.key: s.status for s in rep.stages}["posts:telegram"] == H.STALE
    c = rep.channels[0]
    assert c.cause == "pipeline"
    assert "chan:silent" not in rep.problems             # nur die Pipeline meldet sich, nicht jeder Kanal


def test_run_check_notifies_once_and_retries_on_failure(db):
    from app import models as m
    db.add(P(m, 1, "telegram", "a", published_at=ago(days=30), collected_at=ago(days=30)))
    db.commit()
    sent = []
    fail = {"on": True}

    def sender(title, msg):
        sent.append(msg)
        return not fail["on"]

    H.run_check(db, now=NOW, sender=sender)                       # Senden scheitert -> Zustand nicht gespeichert
    assert len(sent) == 1 and "AUSFALL: Telegram" in sent[0]
    fail["on"] = False
    H.run_check(db, now=NOW + timedelta(minutes=30), sender=sender)   # neuer Versuch
    assert len(sent) == 2
    H.run_check(db, now=NOW + timedelta(minutes=60), sender=sender)   # jetzt ruhig
    assert len(sent) == 2


def test_run_check_no_notify_flag(db):
    sent = []
    H.run_check(db, notify=False, now=NOW, sender=lambda *a: sent.append(a) or True)
    assert sent == []


def test_admin_health_page(db, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    from sqlalchemy.orm import sessionmaker
    monkeypatch.setattr(main, "SessionLocal", sessionmaker(bind=db.get_bind()))
    monkeypatch.setattr(main, "ADMIN_SECRET", "")
    r = TestClient(main.app).get("/admin/health")
    assert r.status_code == 200 and "Quellen-Gesundheit" in r.text and "Pipeline" in r.text


def test_blog_stage_tracks_app_state(db):
    from app import models as m
    db.add(m.AppState(key="blog:2026-09-28", value="{}", updated_at=ago(hours=80)))
    db.commit()
    st = {s.key: s for s in H.build_report(db, NOW).stages}
    assert st["blog"].status == H.STALE and st["blog"].last_at == ago(hours=80)
    db.add(m.AppState(key="blog:2026-09-29", value="{}", updated_at=ago(hours=10)))
    db.commit()
    st = {s.key: s for s in H.build_report(db, NOW).stages}
    assert st["blog"].status == H.OK                                        # neuester Eintrag zaehlt


def test_blog_stage_unknown_without_any_run(db):
    st = {s.key: s for s in H.build_report(db, NOW).stages}
    assert st["blog"].status == H.UNKNOWN and st["blog"].detail == "noch keine Daten"


def test_faktenchecks_missing_table_gets_explicit_hint(db):
    # In den sqlite-Tests existiert die Tabelle "faktenchecks" grundsaetzlich nicht
    # (sie ist kein ORM-Modell) -- das steht hier fuer den Fall nach einem Serverumzug.
    st = {s.key: s for s in H.build_report(db, NOW).stages}
    assert st["faktenchecks"].status == H.UNKNOWN
    assert "existiert nicht" in st["faktenchecks"].detail


def test_faktenchecks_counts_last_successful_run(db):
    from app import models as m
    db.add(m.AppState(key="lastrun:faktenchecks", value="", updated_at=ago(hours=2)))
    db.commit()
    st = {s.key: s for s in H.build_report(db, NOW).stages}
    assert st["faktenchecks"].status == H.OK                 # ruhige Tage ohne neue Checks sind kein Ausfall
    assert "letzter Lauf vor 2 Std." in st["faktenchecks"].detail


def test_faktencheck_feed_stages(db):
    import json
    from app import models as m
    from app.pipeline.faktencheck_matcher import FEED_STATE_PREFIX, MATCH_KEY
    db.add(m.AppState(key=FEED_STATE_PREFIX + "correctiv", value=json.dumps(
        {"ok": True, "last_ok": ago(hours=3).isoformat(), "eintraege": 20, "relevant": 2})))
    db.add(m.AppState(key=FEED_STATE_PREFIX + "mimikama", value=json.dumps(
        {"ok": False, "grund": "HTTP 403", "last_ok": ago(days=6).isoformat(), "fail_since": ago(days=5).isoformat()})))
    db.add(m.AppState(key=FEED_STATE_PREFIX + "belltower", value=json.dumps(
        {"ok": False, "grund": "HTTP 404", "last_ok": None, "fail_since": ago(hours=2).isoformat()})))
    db.add(m.AppState(key=MATCH_KEY, value=json.dumps({"verknuepft": 4, "faktenchecks": 25}), updated_at=ago(hours=5)))
    db.commit()
    st = {s.key: s for s in H.build_report(db, NOW).stages}
    assert st["faktencheck:correctiv"].status == H.OK and "2 AfD-relevant" in st["faktencheck:correctiv"].detail
    assert st["faktencheck:mimikama"].status == H.STALE and "HTTP 403 seit 5 Tagen" in st["faktencheck:mimikama"].detail
    assert st["faktencheck:belltower"].status == H.WARN and "noch nie erreichbar" in st["faktencheck:belltower"].detail
    assert st["faktencheck:tagesschau"].status == H.UNKNOWN
    assert st["faktencheck:abgleich"].status == H.OK and "4 Verknüpfungen" in st["faktencheck:abgleich"].detail
    assert "stage:faktencheck:mimikama:stale" in H.build_report(db, NOW).problems

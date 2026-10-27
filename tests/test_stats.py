import os
from datetime import date, datetime, timedelta, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from app import stats as S

DAY = datetime.now(timezone.utc).replace(hour=10, minute=0, second=0, microsecond=0)   # "heute": Tages-Hashes werden ab dem Folgetag verworfen
UA = "Mozilla/5.0 (X11; Linux x86_64) Firefox/130.0"


@pytest.mark.parametrize("ua,bot", [("Googlebot/2.1 (+http://www.google.com/bot.html)", True),
                                    ("Mozilla/5.0 (compatible; bingbot/2.0)", True), ("curl/8.0", True),
                                    ("python-httpx/0.27", True), ("", True), (UA, False),
                                    ("Mozilla/5.0 (iPhone) Safari/604.1", False)])
def test_is_bot(ua, bot):
    assert S.is_bot(ua) is bot


@pytest.mark.parametrize("ref,dom", [("https://www.google.de/search?q=secret", "google.de"),
                                     ("https://duckduckgo.com/", "duckduckgo.com"),
                                     ("https://afd-monitor.de/trends", None), ("https://www.afd-monitor.de/", None),
                                     ("", None), ("android-app://com.x", None), ("not a url", None),
                                     ("http://abc.onion/x", None), ("https://localhost/", None)])
def test_referrer_domain_never_keeps_path_or_query(ref, dom):
    assert S.referrer_domain(ref, {"afd-monitor.de"}) == dom


def test_search_engine_detection():
    assert S.is_search_engine("www.google.de") and S.is_search_engine("duckduckgo.com")
    assert S.is_search_engine("search.brave.com") and not S.is_search_engine("mastodon.social")


def test_clean_path():
    assert S.clean_path("/trends/?q=1") == "/trends" and S.clean_path("/") == "/"
    assert len(S.clean_path("/" + "a" * 500)) == S.MAX_PATH_LEN


@pytest.fixture()
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import models  # noqa: F401  (registriert alle Tabellen)
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def test_views_visitors_and_flush_accumulates(db):
    c = S.Collector(secret="s")
    for ip in ("1.1.1.1", "1.1.1.1", "2.2.2.2"):
        c.record("/trends", "web", ip=ip, ua=UA, referer="https://duckduckgo.com/?q=x", own_hosts={"afd-monitor.de"}, now=DAY)
    c.record("/trends", "onion", ip="127.0.0.1", ua=UA, now=DAY)
    c.record("/", "bot", ip="9.9.9.9", ua="Googlebot/2.1", now=DAY)
    assert c.flush(db) > 0
    c.record("/trends", "web", ip="3.3.3.3", ua=UA, now=DAY)       # zweiter Flush addiert Aufrufe
    c.flush(db)
    from app.models import PageviewDaily as P, ReferrerDaily as R
    rows = {(r.path, r.channel): (r.views, r.visitors) for r in db.query(P).all()}
    assert rows[("/trends", "web")] == (4, 3)                      # 4 Aufrufe, 3 Besucher (1.1.1.1 doppelt)
    assert rows[("*", "web")] == (4, 3)
    assert rows[("/trends", "onion")] == (1, 0) and rows[("/", "bot")] == (1, 0)    # kein Besucher-Hash fuer Tor/Bots
    assert {(r.domain, r.views) for r in db.query(R).all()} == {("duckduckgo.com", 3)}


def test_nothing_identifying_is_persisted(db):
    c = S.Collector(secret="s")
    c.record("/x", "web", ip="203.0.113.77", ua="UniqueAgent/1.0", referer="https://ex.org/geheim?id=5", own_hosts=set(), now=DAY)
    c.flush(db)
    from sqlalchemy import text
    dump = ""
    for t in ("pageview_daily", "referrer_daily"):
        dump += repr(db.execute(text(f"SELECT * FROM {t}")).fetchall())
    for needle in ("203.0.113.77", "UniqueAgent", "geheim", "id=5", c._visitor(DAY.date(), "203.0.113.77", "UniqueAgent/1.0")):
        assert needle not in dump


def test_visitor_hash_rotates_daily_and_depends_on_secret():
    a, b = S.Collector(secret="s1"), S.Collector(secret="s2")
    d1, d2 = date(2026, 9, 30), date(2026, 10, 1)
    assert a._visitor(d1, "1.1.1.1", UA) == a._visitor(d1, "1.1.1.1", UA)
    assert a._visitor(d1, "1.1.1.1", UA) != a._visitor(d2, "1.1.1.1", UA)
    assert a._visitor(d1, "1.1.1.1", UA) != b._visitor(d1, "1.1.1.1", UA)


def test_path_cardinality_is_capped(db):
    c = S.Collector(secret="s")
    for i in range(S.MAX_KEYS_PER_DAY + 50):
        c.record(f"/p{i}", "web", ip="1.1.1.1", ua=UA, now=DAY)
    c.flush(db)
    from app.models import PageviewDaily as P
    assert db.query(P).filter(P.path != "*").count() <= S.MAX_KEYS_PER_DAY + 1
    assert db.query(P).filter(P.path == "/(weitere)").count() == 1


def test_flush_failure_does_not_raise(db):
    from sqlalchemy import text
    db.execute(text("DROP TABLE pageview_daily")); db.commit()
    c = S.Collector(secret="s")
    c.record("/x", "web", ip="1.1.1.1", ua=UA, now=DAY)
    assert c.flush(db) == 0


def test_report(db):
    c = S.Collector(secret="s")
    today = datetime.now(timezone.utc)
    for i in range(3):
        c.record("/trends", "web", ip=f"1.1.1.{i}", ua=UA, referer="https://www.google.de/", own_hosts=set(), now=today)
    c.record("/", "web", ip="1.1.1.1", ua=UA, now=today - timedelta(days=1))
    c.record("/", "bot", ua="Googlebot/2.1", now=today)
    c.flush(db)
    r = S.report(db, 7)
    assert r["total_views"] == 4 and r["total_visitors"] == 4
    assert r["pages"][0] == ("/trends", 3) and r["split"]["bot"] == 1
    assert r["search_views"] == 3 and len(r["daily"]) == 7


# ── Middleware ───────────────────────────────────────────────────────────────

@pytest.fixture()
def client(db, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker
    from app import main, models as m
    monkeypatch.setattr(main, "SessionLocal", sessionmaker(bind=db.get_bind()))
    monkeypatch.setattr(main, "ADMIN_SECRET", "")
    monkeypatch.setattr(S, "collector", S.Collector(secret="t"))
    return TestClient(main.app)


def _counts(db):
    from app.models import PageviewDaily as P
    return {(r.path, r.channel): r.views for r in db.query(P).all()}


def test_middleware_counts_only_html_pages(client, db):
    from app import main
    H = {"user-agent": UA}
    client.get("/impressum", headers=H)
    client.get("/impressum", headers={**H, "dnt": "1"})            # DNT -> nicht zaehlen
    client.get("/impressum", headers={**H, "sec-gpc": "1"})
    client.get("/static/style.css", headers=H)                     # kein HTML
    client.get("/api/stats/bundesland", headers=H)
    client.get("/healthz", headers=H)
    client.get("/gibtsnicht", headers=H)                           # 404
    client.get("/impressum", headers={"user-agent": "Googlebot/2.1"})
    client.get("/impressum", headers={**H, "host": "abcdef.onion"})
    S.collector.flush(db)
    c = _counts(db)
    assert c[("/impressum", "web")] == 1 and c[("/impressum", "bot")] == 1 and c[("/impressum", "onion")] == 1
    assert not any(k[0].startswith(("/static", "/api", "/healthz", "/gibtsnicht")) for k in c)


def test_admin_statistik_page(client, db):
    client.get("/impressum", headers={"user-agent": UA, "referer": "https://www.google.de/search?q=x"})
    r = client.get("/admin/statistik?tage=7")
    assert r.status_code == 200 and "Meistgelesen" in r.text and "google.de" in r.text
    assert "q=x" not in r.text

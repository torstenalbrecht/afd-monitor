import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from app.widerstand_pages import build_ics, event_jsonld, find_city, jsonld_script, slugify_city


def ev(**kw):
    base = dict(id="abc", title="Demo, gegen; Rechts", city="Dresden", starts_at=datetime(2026, 10, 3, 12, 0, tzinfo=timezone.utc),
                meeting_point="Altmarkt", organizer="Bündnis", url="https://example.org/x", description="Zeile1\nZeile2",
                lat=51.05, lon=13.74)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("name,slug", [("Dresden", "dresden"), ("Düsseldorf", "duesseldorf"),
                                       ("Halle (Saale)", "halle-saale"), ("  Frankfurt am Main ", "frankfurt-am-main"),
                                       ("Würzburg", "wuerzburg"), ("Gießen", "giessen"), ("", "")])
def test_slug(name, slug):
    assert slugify_city(name) == slug


def test_find_city():
    assert find_city("halle-saale", ["Halle", "Halle (Saale)"]) == "Halle (Saale)"
    assert find_city("nope", ["Halle"]) is None


def test_ics_escape_fold_and_fields():
    e = ev(title="ä" * 60 + ", x;y")          # lang + Umlaute -> muss UTF-8-sicher gefaltet werden
    ics = build_ics([e], now=datetime(2026, 9, 30, tzinfo=timezone.utc))
    assert ics.startswith("BEGIN:VCALENDAR\r\n") and ics.endswith("END:VCALENDAR\r\n")
    assert "DTSTART:20261003T120000Z" in ics and "DTEND:20261003T140000Z" in ics
    assert "UID:abc@afd-monitor.de" in ics
    for line in ics.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75
    unfolded = ics.replace("\r\n ", "")
    assert "\\," in unfolded and "\\;" in unfolded and "\\n" in unfolded
    assert "\n" not in unfolded.replace("\r\n", "")          # kein rohes LF im Inhalt       # Escaping
    assert "LOCATION:Altmarkt\\, Dresden" in unfolded
    # Falten darf kein Zeichen zerreissen
    unfolded.encode("utf-8").decode("utf-8")


def test_ics_empty():
    ics = build_ics([])
    assert "VEVENT" not in ics and "END:VCALENDAR" in ics


def test_jsonld_no_script_breakout():
    e = ev(title="</script><script>alert(1)</script>")
    s = jsonld_script([e])
    assert "</script>" not in s and "<" not in s
    import json
    assert json.loads(s)["@graph"][0]["name"] == "</script><script>alert(1)</script>"


def test_jsonld_fields():
    d = event_jsonld(ev())
    assert d["@type"] == "Event" and d["location"]["geo"]["latitude"] == 51.05
    assert d["location"]["address"]["addressLocality"] == "Dresden"
    d2 = event_jsonld(ev(lat=None, lon=None, organizer=None, url=None, description=None))
    assert "geo" not in d2["location"] and "organizer" not in d2


# ── HTTP-Routen ──────────────────────────────────────────────────────────────

@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import models as m
    from app import main
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng, tables=[m.Demonstration.__table__])
    Session = sessionmaker(bind=eng)
    monkeypatch.setattr(main, "SessionLocal", Session)
    now = datetime.now(timezone.utc)
    s = Session()
    s.add_all([
        m.Demonstration(title="Kommt", city="Dresden", bundesland="SN", lat=51.05, lon=13.74,
                        starts_at=now + timedelta(days=3), status="approved"),
        m.Demonstration(title="Kommt auch", city="Halle (Saale)", starts_at=now + timedelta(days=5), status="approved"),
        m.Demonstration(title="Vorbei", city="Jena", starts_at=now - timedelta(days=10), status="approved"),
        m.Demonstration(title="Geheim", city="Leipzig", starts_at=now + timedelta(days=2), status="pending"),
    ])
    s.commit()
    s.close()
    return TestClient(main.app)


def test_city_page(client):
    r = client.get("/widerstand/dresden")
    assert r.status_code == 200
    assert "Kommt" in r.text and "application/ld+json" in r.text and "index, follow" in r.text
    assert "/widerstand/halle-saale" in r.text            # interne Verlinkung


def test_city_page_past_only_is_noindex(client):
    r = client.get("/widerstand/jena")
    assert r.status_code == 200 and "noindex" in r.text and "application/ld+json" not in r.text.split("</header>")[1]


def test_city_unknown_or_pending_404(client):
    assert client.get("/widerstand/leipzig").status_code == 404     # nur pending
    assert client.get("/widerstand/gibtsnicht").status_code == 404
    assert client.get("/widerstand/einreichen").status_code == 404


def test_ics_routes(client):
    r = client.get("/widerstand.ics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/calendar")
    assert r.text.count("BEGIN:VEVENT") == 2 and "Geheim" not in r.text and "Vorbei" not in r.text
    r = client.get("/widerstand/dresden.ics")
    assert r.status_code == 200 and r.text.count("BEGIN:VEVENT") == 1
    assert client.get("/widerstand/leipzig.ics").status_code == 404


def test_api_has_slug(client):
    ev_ = client.get("/api/widerstand").json()["events"]
    assert {e["slug"] for e in ev_} == {"dresden", "halle-saale"}


def test_sitemap_contains_city_pages(client):
    from app import main
    x = client.get("/sitemap.xml").text
    assert "/widerstand/dresden<" in x and "/widerstand/halle-saale<" in x
    assert "/widerstand/jena" not in x and "/widerstand/leipzig" not in x

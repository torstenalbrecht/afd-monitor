import os
from datetime import date, datetime, timedelta, timezone

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import pytest
from fastapi.testclient import TestClient


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None):
        self.host = host

    def starttls(self):
        pass

    def login(self, u, p):
        pass

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)

    def quit(self):
        pass


@pytest.fixture()
def env(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import main, models, newsletter  # noqa: F401
    from app.config import get_settings
    from app.db import Base
    import app.db
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    S = sessionmaker(bind=eng)
    monkeypatch.setattr(main, "SessionLocal", S)
    monkeypatch.setattr(app.db, "SessionLocal", S)
    monkeypatch.setattr(main, "ADMIN_SECRET", "")
    monkeypatch.setattr(main, "ADMIN_ALLOW_OPEN", True)
    s = get_settings()
    monkeypatch.setattr(s, "smtp_host", "mail.example.org")
    monkeypatch.setattr(s, "newsletter_from", "AfD-Monitor <newsletter@afd-monitor.de>")
    monkeypatch.setattr(newsletter.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(newsletter, "SEND_PAUSE", 0)
    main._nl_hits.clear()
    FakeSMTP.sent = []
    return TestClient(main.app), S


def _link(msg, part):
    import re
    body = msg.get_body(("plain",)).get_content()
    return re.search(r"https?://\S+" + part + r"/\S+", body).group(0)


def test_double_opt_in_send_and_unsubscribe(env):
    c, S = env
    from app import newsletter
    from app.blog import store
    from app.models import BlogPost, NewsletterSubscriber

    page = c.get("/newsletter")
    assert page.status_code == 200 and 'name="email"' in page.text
    seite = c.get("/methodik").text
    assert 'class="nav-link  " ' not in seite and '<a href="/newsletter" class="nav-link' in seite
    nav = seite.split('aria-label="Hauptnavigation"', 1)[1]
    assert nav.index("Einordnung") < nav.index(">In eigener Sache</a>") < nav.index("Über")
    assert ">Blog</a>" not in nav and ">Instagram</a>" not in nav and ">X</a>" not in nav
    r = c.post("/newsletter", data={"email": "Leser@Example.org ", "zustimmung": "1", "woechentlich": "1"})
    assert r.status_code == 200 and "Bestätigungslink" in r.text
    assert len(FakeSMTP.sent) == 1 and FakeSMTP.sent[0]["To"] == "leser@example.org"
    confirm_url = _link(FakeSMTP.sent[0], "/newsletter/bestaetigen")

    # zweite Anmeldung derselben Adresse: gleiche Antwort, keine zweite Mail (Sperrfrist)
    assert "Bestätigungslink" in c.post("/newsletter", data={"email": "leser@example.org", "zustimmung": "1", "woechentlich": "1"}).text
    assert len(FakeSMTP.sent) == 1

    # vor der Bestaetigung bekommt niemand etwas
    with S() as db:
        db.add(BlogPost(slug="wochenbericht-2026-w45", title="Die Woche 45", kind="wochenbericht",
                        day=date(2026, 11, 9), body_md="## Zahlen\n\n- 1.234 Beiträge", status="published",
                        published_at=datetime.now(timezone.utc)))
        db.commit()
        assert newsletter.send_issue(db)["empfaenger"] == 0
        db.query(__import__("app.models", fromlist=["NewsletterIssue"]).NewsletterIssue).delete()
        db.commit()

    path = confirm_url.split("afd-monitor.de", 1)[-1]
    assert "angemeldet" in c.get(path).text
    FakeSMTP.sent = []
    with S() as db:
        res = newsletter.send_issue(db)
        assert res["status"] == "verschickt" and res["empfaenger"] == 1
        assert newsletter.send_issue(db)["status"] == "uebersprungen"     # nie doppelt
    msg = FakeSMTP.sent[0]
    assert msg["Subject"] == "Die Woche 45"
    assert msg["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    html = msg.get_body(("html",)).get_content()
    assert "Abmelden" in html and "/newsletter/abmelden/" in html and "1.234" in html
    unsub = msg["List-Unsubscribe"].strip("<>").split("afd-monitor.de", 1)[-1]

    # GET meldet nicht ab (Link-Vorschauen), zeigt die Auswahl; POST meldet ab (One-Click)
    assert "Ganz abbestellen" in c.get(unsub).text
    with S() as db:
        assert db.query(NewsletterSubscriber).one().unsubscribed_at is None
    assert "abgemeldet" in c.post(unsub).text
    with S() as db:
        assert db.query(NewsletterSubscriber).one().unsubscribed_at is not None
        assert newsletter.send_issue(db, force=True)["empfaenger"] == 0


def test_invalid_honeypot_consent_ratelimit_and_off(env, monkeypatch):
    c, S = env
    from app import main, newsletter
    from app.config import get_settings
    assert c.post("/newsletter", data={"email": "kein-at", "zustimmung": "1", "woechentlich": "1"}).status_code == 400
    assert c.post("/newsletter", data={"email": "a@b.de"}).status_code == 400            # ohne Zustimmung
    r = c.post("/newsletter", data={"email": "bot@b.de", "zustimmung": "1", "website": "x"})
    assert r.status_code == 200 and not FakeSMTP.sent                                  # Honeypot: still nichts
    for i in range(5):
        c.post("/newsletter", data={"email": f"x{i}@b.de", "zustimmung": "1", "woechentlich": "1"})
    assert c.post("/newsletter", data={"email": "y@b.de", "zustimmung": "1", "woechentlich": "1"}).status_code == 429
    assert c.post("/newsletter", data={"email": "z@b.de", "zustimmung": "1", "woechentlich": "1"},
                  headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert c.get("/newsletter/bestaetigen/falsch").status_code == 404
    monkeypatch.setattr(get_settings(), "smtp_host", "")
    assert not newsletter.enabled()
    assert 'href="/newsletter"' not in c.get("/methodik").text                         # Box + Link weg
    assert "noch nicht eingerichtet" in c.get("/newsletter").text


def test_cleanup_and_no_ip_stored(env):
    c, S = env
    from app import newsletter
    from app.models import NewsletterSubscriber as N
    c.post("/newsletter", data={"email": "alt@b.de", "zustimmung": "1", "woechentlich": "1"})
    with S() as db:
        row = db.query(N).one()
        assert not any("ip" in col.name for col in N.__table__.columns)
        row.created_at = datetime.now(timezone.utc) - timedelta(days=8)
        db.commit()
        assert newsletter.cleanup(db)["unbestaetigt"] == 1
        assert db.query(N).count() == 0


def test_admin_send_test_mail(env):
    c, S = env
    from app.models import BlogPost
    with S() as db:
        db.add(BlogPost(slug="wochenbericht-2026-w46", title="Woche 46", kind="wochenbericht", day=date(2026, 11, 16),
                        body_md="Text", status="published", published_at=datetime.now(timezone.utc)))
        db.commit()
    r = c.post("/admin/blog/wochenbericht-2026-w46/newsletter/send", data={"test_to": "me@b.de"}, follow_redirects=False)
    assert r.status_code == 303 and "verschickt" in r.headers["location"]
    assert FakeSMTP.sent[-1]["To"] == "me@b.de"
    a = c.get("/admin/newsletter")
    assert a.status_code == 200 and "aktive Abonnements" in a.text
    assert "Disallow: /newsletter/" in c.get("/robots.txt").text


def test_daily_choice_and_prefs(env):
    c, S = env
    from app import newsletter
    from app.models import BlogPost, NewsletterSubscriber as N
    today = datetime.now(timezone.utc).date()
    assert c.post("/newsletter", data={"email": "n@b.de", "zustimmung": "1"}).status_code == 400   # nichts gewaehlt
    c.post("/newsletter", data={"email": "t@b.de", "zustimmung": "1", "taeglich": "1"})
    c.post("/newsletter", data={"email": "w@b.de", "zustimmung": "1", "woechentlich": "1"})
    with S() as db:
        for r in db.query(N):
            r.confirmed_at = datetime.now(timezone.utc)
        db.add_all([
            BlogPost(slug="tb-heute", title="Tagesbericht", kind="tagesbericht", day=today - timedelta(days=1),
                     body_md="Text", status="published", published_at=datetime.now(timezone.utc)),
            BlogPost(slug="satire-heute", title="Satire", kind="satire", day=today, body_md="x", status="published"),
            BlogPost(slug="wb", title="Woche", kind="wochenbericht", day=today, body_md="x", status="published")])
        db.commit()
        FakeSMTP.sent = []
        assert newsletter.send_issue(db, kind="tagesbericht")["empfaenger"] == 1
        assert [m["To"] for m in FakeSMTP.sent] == ["t@b.de"]
        assert newsletter.send_issue(db, kind="tagesbericht")["status"] == "uebersprungen"
        assert newsletter.send_issue(db, kind="wochenbericht")["empfaenger"] == 1
        assert FakeSMTP.sent[-1]["To"] == "w@b.de"
        assert newsletter.send_issue(db, "satire-heute")["status"] == "fehler"
        tok = db.query(N).filter_by(email="w@b.de").one().token
    # Auswahl ueber den persoenlichen Link aendern
    page = c.get(f"/newsletter/abmelden/{tok}").text
    assert "Auswahl speichern" in page
    assert "Gespeichert" in c.post(f"/newsletter/einstellungen/{tok}", data={"taeglich": "1"}).text
    with S() as db:
        r = db.query(N).filter_by(email="w@b.de").one()
        assert r.daily and not r.weekly and r.unsubscribed_at is None
    assert "abgemeldet" in c.post(f"/newsletter/einstellungen/{tok}", data={}).text   # nichts gewaehlt = abmelden
    # alter Tagesbericht geht nicht automatisch raus
    with S() as db:
        db.add(BlogPost(slug="tb-alt", title="alt", kind="tagesbericht", day=today - timedelta(days=5),
                        body_md="x", status="published"))
        db.query(BlogPost).filter_by(slug="tb-heute").delete()
        db.commit()
        assert newsletter.send_issue(db, kind="tagesbericht")["status"] == "uebersprungen"

from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import security_txt as S


def test_inhalt(monkeypatch):
    monkeypatch.delenv("SECURITY_CONTACT", raising=False)
    monkeypatch.delenv("SECURITY_POLICY", raising=False)
    txt = S.build("https://afd-monitor.de/", datetime(2026, 12, 6, 15, 30, tzinfo=timezone.utc))
    assert "Contact: mailto:kontakt@afd-monitor.de\n" in txt
    assert "Contact: https://afd-monitor.de/kontakt\n" in txt
    assert "Expires: 2027-06-04T00:00:00Z\n" in txt
    assert "Encryption: https://afd-monitor.de/pgp.asc\n" in txt
    assert "Canonical: https://afd-monitor.de/.well-known/security.txt\n" in txt
    assert "Policy" not in txt


def test_einstellungen(monkeypatch):
    monkeypatch.setenv("SECURITY_CONTACT", "mailto:a@b.de, https://x.de/melden")
    monkeypatch.setenv("SECURITY_TXT_DAYS", "9999")
    monkeypatch.setenv("SECURITY_POLICY", "https://afd-monitor.de/methodik")
    txt = S.build("https://afd-monitor.de", datetime(2026, 1, 1, tzinfo=timezone.utc))
    assert "Contact: mailto:a@b.de\nContact: https://x.de/melden\n" in txt
    assert "Expires: 2026-12-31T00:00:00Z" in txt          # hoechstens 364 Tage
    assert "Policy: https://afd-monitor.de/methodik" in txt


def test_routen():
    app = FastAPI(); app.include_router(S.router)
    c = TestClient(app)
    r = c.get("/.well-known/security.txt")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain") and "Expires:" in r.text
    r = c.get("/security.txt", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/.well-known/security.txt"

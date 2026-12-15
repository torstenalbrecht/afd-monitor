import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from fastapi.testclient import TestClient


def test_unterstuetzen_page():
    from app import main
    c = TestClient(main.app)
    r = c.get("/unterstuetzen")
    assert r.status_code == 200
    html = r.text
    for anchor in ('id="weiterentwickeln"', 'id="verbreiten"', 'id="finanzieren"'):
        assert anchor in html
    assert main.DONATE_URL in html and "Jetzt spenden" in html
    assert 'href="/unterstuetzen"' in html                      # Kopfzeile, Menü, Fußzeile
    assert 'href="/material"' in html
    assert "Spendenquittungen" in html
    assert "Allow: /unterstuetzen" in c.get("/robots.txt").text
    assert "Allow: /material" in c.get("/robots.txt").text

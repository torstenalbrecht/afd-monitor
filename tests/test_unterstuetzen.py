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
    assert 'href="/unterstuetzen"' in html                      # Menü „Über AfD-Monitor“
    assert "Spendenquittungen" in html
    plakat = os.path.isfile(os.path.join(os.path.dirname(main.__file__), "static", "plakat-a4.pdf"))
    assert ("plakat-a4.pdf" in html) == plakat
    assert "Allow: /unterstuetzen" in c.get("/robots.txt").text

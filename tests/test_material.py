import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from fastapi.testclient import TestClient

from app import material as M


def test_groesse():
    assert M.groesse(1500) == "2 KB"
    assert M.groesse(930_000) == "930 KB"
    assert M.groesse(1_250_000) == "1,2 MB"


def test_katalog_nur_vorhandene(tmp_path):
    (tmp_path / "vorschau").mkdir()
    (tmp_path / "flyer-a5.pdf").write_bytes(b"%PDF" + b"0" * 3000)
    (tmp_path / "vorschau" / "flyer-a5.webp").write_bytes(b"x")
    k = M.katalog(tmp_path)
    assert [g["key"] for g in k] == ["flyer"]
    e = k[0]["eintraege"]
    assert len(e) == 1 and e[0]["titel"] == "Flyer A5"
    assert [d["url"] for d in e[0]["dateien"]] == ["/static/material/flyer-a5.pdf"]   # 2-auf-A4 fehlt -> nicht gezeigt
    assert e[0]["vorschau"].endswith("flyer-a5.webp")
    assert M.katalog(tmp_path / "leer") == []


def test_alle_dateien_im_repo():
    """Jede Datei aus dem Katalog liegt auch wirklich in app/static/material."""
    for _, _, _, items in M.GRUPPEN:
        for it in items:
            assert (M.DIR / "vorschau" / f"{it.vorschau}.webp").is_file(), it.vorschau
            for _, fn in it.dateien:
                assert (M.DIR / fn).is_file(), fn


def test_seite():
    from app import main
    c = TestClient(main.app)
    r = c.get("/material")
    assert r.status_code == 200
    for t in ("Flyer A5", "Wer zahlt die AfD?", "/static/material/flyer-a6-4fach-a4.pdf", "V.i.S.d.P."):
        assert t in r.text
    assert c.get("/static/material/flyer-a5.pdf").status_code == 200

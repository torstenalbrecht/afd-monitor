"""Nicht-oeffentliche Videoseiten /teilen/<schluessel>."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.video import teilen


def _client(tmp_path, monkeypatch):
    monkeypatch.setattr(teilen, "share_root", lambda: tmp_path / "teilen")
    app = FastAPI(); app.include_router(teilen.router)
    return TestClient(app)


def test_seite_datei_und_bereich(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    src = tmp_path / "clip.mp4"; src.write_bytes(bytes(range(256)) * 40)
    token = teilen.add([str(src)], titel="Für WIZO", text="Hallo")
    r = c.get(f"/teilen/{token}")
    assert r.status_code == 200 and "Für WIZO" in r.text and "noindex" in r.headers["x-robots-tag"]
    r = c.get(f"/teilen/{token}/clip.mp4", headers={"Range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == bytes(range(10, 20))
    assert r.headers["content-range"] == f"bytes 10-19/{256 * 40}"
    assert c.get(f"/teilen/{token}/clip.mp4").content == src.read_bytes()


def test_unbekannt_und_unsicher(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    assert c.get("/teilen/kurz").status_code == 404
    assert c.get("/teilen/" + "a" * 32).status_code == 404
    src = tmp_path / "x.mp4"; src.write_bytes(b"x")
    token = teilen.add([str(src)])
    assert c.get(f"/teilen/{token}/meta.json").status_code == 404
    assert c.get(f"/teilen/{token}/..%2Fx.mp4").status_code == 404

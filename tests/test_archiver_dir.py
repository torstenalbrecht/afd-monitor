from datetime import datetime, timezone


def test_screenshot_dir_not_writable_returns_none(monkeypatch, tmp_path, caplog):
    from app.pipeline import archiver as A
    blocked = tmp_path / "ro"
    blocked.write_text("keine Datei-Ordner hier")            # Datei statt Ordner -> mkdir scheitert
    monkeypatch.setattr(A, "SCREENSHOT_DIR", blocked / "screenshots")
    monkeypatch.setattr(A, "_dir_warned", False)
    d = datetime(2026, 11, 9, tzinfo=timezone.utc)
    assert A._screenshot_path("p1", d) is None
    assert A._screenshot_path("p2", d) is None
    assert sum("nicht beschreibbar" in r.message for r in caplog.records) == 1   # nur einmal gewarnt


def test_screenshot_dir_default_under_app_data(monkeypatch, tmp_path):
    from app.pipeline import archiver as A
    assert str(A.SCREENSHOT_DIR).startswith("/app/data/archives") or "ARCHIVE_SCREENSHOT_DIR" in __import__("os").environ
    monkeypatch.setattr(A, "SCREENSHOT_DIR", tmp_path / "s")
    p = A._screenshot_path("abc", datetime(2026, 11, 9, tzinfo=timezone.utc))
    assert p == tmp_path / "s" / "2026-11" / "abc.png" and p.parent.is_dir()

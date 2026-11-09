import importlib.util
from pathlib import Path

import pytest


def _load():
    spec = importlib.util.spec_from_file_location("rpd", Path(__file__).parent.parent / "scripts/run_pipeline_daily.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_failed_stage_gives_nonzero_exit(monkeypatch):
    m = _load()
    monkeypatch.setattr(m, "check_all_sources", lambda db: None)

    def boom(db, bundeslaender=None):
        raise RuntimeError("Batch-Timeout")
    monkeypatch.setattr(m, "generate_daily_summaries", boom)
    monkeypatch.setattr(m, "SessionLocal", lambda: type("D", (), {"execute": lambda self, q: [], "close": lambda self: None})())
    with pytest.raises(SystemExit) as e:
        m.main()
    assert e.value.code == 1 and m.FAILED == ["summaries"]

import os
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
import httpx
from app import llm_batch as L


def _reqs(n):
    return [{"custom_id": f"r-{i}", "model_key": "triage", "messages": [{"role": "user", "content": "x"}]} for i in range(n)]


def _patch(monkeypatch, handler):
    real = httpx.Client
    monkeypatch.setattr(L.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(L.get_settings(), "ollama_concurrency", 1)


def test_stops_after_consecutive_timeouts(monkeypatch, caplog):
    calls = []
    def handler(req):
        calls.append(1)
        raise httpx.ReadTimeout("timed out", request=req)
    _patch(monkeypatch, handler)
    res = L._run_ollama(_reqs(10))
    assert len(calls) == L.OLLAMA_MAX_FAILURES
    assert set(res) == {"r-0", "r-1"} and res["r-0"] is None        # angefragt, gescheitert
    assert "8 von 10 Anfragen ausgelassen" in caplog.text


def test_success_resets_and_budget_skips(monkeypatch):
    _patch(monkeypatch, lambda req: httpx.Response(200, json={"message": {"content": "ok"}}))
    assert L._run_ollama(_reqs(3)) == {"r-0": "ok", "r-1": "ok", "r-2": "ok"}
    assert L._run_ollama(_reqs(3), budget_seconds=-1) == {}


def test_link_note_cleanup_and_long_urls():
    from app.pipeline import link_follower as F
    raw = "Hier ist eine mögliche Paraphrase des Artikels in 2-3 Sätzen für ein Monitoring-Dashboard:\n\n* Satz eins.\n* Satz zwei."
    assert F.clean_note(raw) == "Satz eins. Satz zwei."
    assert F.clean_note("Der Artikel beschreibt X.") == "Der Artikel beschreibt X."
    long = "https://example.org/" + "a" * 2100
    assert F.extract_urls(f"siehe {long} und https://ok.example/x") == ["https://ok.example/x"]

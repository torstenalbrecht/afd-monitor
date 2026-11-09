"""LLM-Aufrufe ueber Anthropic Batch API oder Ollama.

Provider-Logik:
- model_key="default" → Anthropic Batch API (Tageszusammenfassung, Agent-Notizen)
- model_key="triage"  → Ollama llama3.2:3b (stündlich, kostenlos)
- model_key="agent"   → Ollama qwen2.5:7b (Investigation Agent)

Steuerung ueber .env:
  LLM_PROVIDER=anthropic
  LLM_PROVIDER_TRIAGE=ollama
"""
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

# Claude Haiku 5.5 (ab 10/2026): ca. ein Zehntel des Preises von Haiku 4.5. Ueberschreibbar mit ANTHROPIC_MODEL.
# Haiku 5.5 denkt standardmaessig ("adaptive thinking"); Denk-Tokens zaehlen gegen max_tokens. Fuer unsere kurzen,
# klar umrissenen Aufgaben schalten wir das Denken ab und setzen den Aufwand ("effort") je Aufgabe.
# temperature/top_p/top_k und Assistant-Prefill werden von Haiku 5.5 nicht akzeptiert -- hier nirgends verwendet.
DEFAULT_ANTHROPIC_MODEL = "claude-haiku-5-5"
_EFFORT = {"triage": "low", "agent": "low", "default": "medium"}


def _anthropic_model() -> str:
    import os
    return os.environ.get("ANTHROPIC_MODEL", "").strip() or DEFAULT_ANTHROPIC_MODEL


def _anthropic_extra(model_key: str, effort: Optional[str] = None) -> dict:
    """Zusatzfelder fuer Haiku 5.5 (und neuere Modelle mit effort). Fuer aeltere Modelle (Haiku 4.5) nichts senden."""
    model = _anthropic_model()
    if "haiku-4" in model or "haiku-3" in model or "sonnet-4-5" in model:
        return {}
    return {"thinking": {"type": "disabled"},
            "output_config": {"effort": effort or _EFFORT.get(model_key, "medium")}}


def _provider_for(model_key: str) -> str:
    s = get_settings()
    if model_key == "triage":
        return s.llm_provider_triage or s.llm_provider
    if model_key == "agent":
        # Agent laeuft auf Ollama (qwen2.5:7b) wenn konfiguriert
        return s.llm_provider_triage or s.llm_provider
    # "default" → immer der Haupt-Provider (anthropic fuer Zusammenfassungen)
    return s.llm_provider


def resolve_model(model_key: str) -> str:
    s = get_settings()
    if _provider_for(model_key) == "ollama":
        mapping = {
            "triage":  s.ollama_model_triage,
            "agent":   s.ollama_model_default,
            "default": s.ollama_model_default,
        }
        return mapping.get(model_key, s.ollama_model_default)
    return _anthropic_model()


def submit_and_wait(requests: list, poll_interval: int = 15, timeout: int = 1800,
                    budget_seconds: Optional[float] = None) -> dict:
    """Ergebnis je custom_id. Bei Ollama fehlen Eintraege, die wegen Zeitbudget oder
    Ausfall (OLLAMA_MAX_FAILURES Fehler in Folge) gar nicht erst angefragt wurden."""
    if not requests:
        return {}
    model_key = requests[0].get("model_key", "default")
    if _provider_for(model_key) == "ollama":
        return _run_ollama(requests, budget_seconds)
    return _run_anthropic_batch(requests, poll_interval, timeout)


def _run_anthropic_batch(requests: list, poll_interval: int, timeout: int) -> dict:
    import anthropic
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    s = get_settings()
    if not s.anthropic_api_key:
        logger.warning("ANTHROPIC_API_KEY fehlt -- Batch-Requests uebersprungen.")
        return {}

    client = anthropic.Anthropic(api_key=s.anthropic_api_key)
    batch_requests = [
        Request(
            custom_id=r["custom_id"],
            params=MessageCreateParamsNonStreaming(
                model=resolve_model(r.get("model_key", "default")),
                max_tokens=r["max_tokens"],
                system=r.get("system"),
                messages=r["messages"],
                **_anthropic_extra(r.get("model_key", "default"), r.get("effort")),
            ),
        )
        for r in requests
    ]
    batch = client.messages.batches.create(requests=batch_requests)
    logger.info("Batch eingereicht: %s (%d Requests)", batch.id, len(requests))

    waited = 0
    while True:
        batch = client.messages.batches.retrieve(batch.id)
        if batch.processing_status == "ended":
            break
        if waited >= timeout:
            logger.warning("Batch-Timeout nach %ds (%s laeuft bei Anthropic weiter, Ergebnis wird verworfen).",
                           timeout, batch.id)
            return {}
        time.sleep(poll_interval)
        waited += poll_interval

    results = {}
    for entry in client.messages.batches.results(batch.id):
        if entry.result.type == "succeeded":
            results[entry.custom_id] = "".join(
                b.text for b in entry.result.message.content if b.type == "text"
            )
        else:
            logger.warning("Batch-Eintrag %s fehlgeschlagen: %s", entry.custom_id, entry.result.type)
            results[entry.custom_id] = None
    return results


OLLAMA_MAX_FAILURES = 2      # so viele Timeouts/Verbindungsfehler in Folge -> Rest dieses Aufrufs auslassen


def run_anthropic_direct(requests: list, max_workers: int = 4, timeout: float = 60) -> dict:
    """Sofortige (nicht gebatchte) Anthropic-Aufrufe -- fuer den Triage-Ueberlauf, der im selben Lauf
    fertig sein muss. Ergebnis wie submit_and_wait; fehlgeschlagene Eintraege fehlen."""
    s = get_settings()
    if not s.anthropic_api_key or not requests:
        if requests:
            logger.warning("ANTHROPIC_API_KEY fehlt -- Ueberlauf an Anthropic uebersprungen.")
        return {}
    import anthropic
    client = anthropic.Anthropic(api_key=s.anthropic_api_key, timeout=timeout, max_retries=2)
    results = {}

    def one(r):
        try:
            msg = client.messages.create(
                model=_anthropic_model(), max_tokens=r["max_tokens"], system=r.get("system") or anthropic.NOT_GIVEN,
                messages=r["messages"], extra_body=_anthropic_extra(r.get("model_key", "default"), r.get("effort")))
            return r["custom_id"], "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        except Exception as exc:
            logger.warning("Anthropic-Fehler %s: %s", r["custom_id"], type(exc).__name__)
            return r["custom_id"], None

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for cid, text in pool.map(one, requests):
            if text is not None:
                results[cid] = text
    return results


def _run_ollama(requests: list, budget_seconds: Optional[float] = None) -> dict:
    import threading
    s = get_settings()
    results = {}
    state = {"fails": 0, "stopped": None}
    lock = threading.Lock()
    deadline = time.monotonic() + budget_seconds if budget_seconds else None

    def call_one(r):
        with lock:
            if state["stopped"] is None and deadline and time.monotonic() > deadline:
                state["stopped"] = "Zeitbudget aufgebraucht"
            if state["stopped"]:
                return r["custom_id"], _SKIPPED
        msgs = []
        if r.get("system"):
            msgs.append({"role": "system", "content": r["system"]})
        msgs.extend(r["messages"])
        try:
            with httpx.Client(timeout=s.ollama_timeout_seconds) as client:
                resp = client.post(
                    f"{s.ollama_base_url}/api/chat",
                    json={
                        "model": resolve_model(r.get("model_key", "default")),
                        "messages": msgs,
                        "stream": False,
                        "options": {"num_predict": r.get("max_tokens", 1000)},
                    },
                )
                resp.raise_for_status()
                with lock:
                    state["fails"] = 0
                return r["custom_id"], resp.json().get("message", {}).get("content")
        except Exception as exc:
            logger.warning("Ollama-Fehler %s: %s", r["custom_id"], exc)
            if isinstance(exc, httpx.TransportError):          # Timeout / nicht erreichbar, kein Inhaltsfehler
                with lock:
                    state["fails"] += 1
                    if state["fails"] >= OLLAMA_MAX_FAILURES and not state["stopped"]:
                        state["stopped"] = f"{state['fails']} Fehler in Folge"
            return r["custom_id"], None

    with ThreadPoolExecutor(max_workers=max(1, s.ollama_concurrency)) as pool:
        for future in as_completed([pool.submit(call_one, r) for r in requests]):
            cid, text = future.result()
            if text is not _SKIPPED:
                results[cid] = text
    skipped = len(requests) - len(results)
    if skipped:
        logger.warning("Ollama: %d von %d Anfragen ausgelassen (%s) -- naechster Lauf holt sie nach. "
                       "Auslastung pruefen: docker compose exec ollama ollama ps",
                       skipped, len(requests), state["stopped"])
    return results


_SKIPPED = object()

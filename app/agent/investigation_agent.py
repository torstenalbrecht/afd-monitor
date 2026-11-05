"""Untersuchungs-Agent -- laeuft auf Ollama (qwen2.5:7b) via OpenAI-kompatiblem Endpoint."""
import json
import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.tools import TOOLS, execute_tool
from app.config import get_settings
from app.models import Post

logger = logging.getLogger(__name__)
MAX_STEPS = 6


class AgentUnavailable(Exception):
    """Ollama nicht erreichbar -- der Post bleibt unbearbeitet und kommt beim naechsten Lauf wieder dran."""

SYSTEM_PROMPT = """\
Du untersuchst einen einzelnen Post im journalistischen AfD-Monitoring.
Entscheide ob er relevant ist, hol dir bei Bedarf Kontext ueber die Tools,
schliesse mit finish_investigation ab.
Sei sparsam mit Tool-Aufrufen -- die meisten Posts brauchen keinen einzigen.
Antworte immer auf Deutsch."""


def _tools_for_ollama() -> list:
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["input_schema"],
            }
        }
        for tool in TOOLS
    ]


def investigate_post(db: Session, post: Post, deadline: Optional[float] = None) -> Optional[dict]:
    settings = get_settings()
    import time
    try:
        import httpx
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": (
                f"Quelle: {post.source}:{post.channel_or_account}\n"
                f"Veroeffentlicht: {post.published_at:%Y-%m-%d %H:%M}\n"
                f"Text:\n{post.text}"
            )},
        ]

        for step in range(1, MAX_STEPS + 1):
            timeout = settings.ollama_timeout_seconds
            if deadline is not None:      # nie laenger warten, als das Zeitbudget des Laufs noch hergibt
                timeout = max(20.0, min(timeout, deadline - time.monotonic()))
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(
                    f"{settings.ollama_base_url}/v1/chat/completions",
                    json={
                        "model": settings.ollama_model_default,
                        "messages": messages,
                        "tools": _tools_for_ollama(),
                        "stream": False,
                    },
                )
                resp.raise_for_status()
                data = resp.json()

            message = data["choices"][0]["message"]
            messages.append(message)
            tool_calls = message.get("tool_calls") or []

            # finish_investigation gefunden?
            finish = next(
                (tc for tc in tool_calls if tc["function"]["name"] == "finish_investigation"),
                None
            )
            if finish:
                try:
                    args = json.loads(finish["function"]["arguments"])
                except Exception:
                    args = {"relevant": True, "note": "Parse-Fehler"}
                args["steps_taken"] = step
                _persist(db, post, args)
                return args

            # Kein Tool-Call: direkte Textantwort auswerten
            if not tool_calls:
                content = message.get("content", "")
                result = {
                    "relevant": "relevant" in content.lower() or "wichtig" in content.lower(),
                    "note": content[:300] or "Keine Begruendung.",
                    "steps_taken": step,
                }
                _persist(db, post, result)
                return result

            # Tool-Calls ausfuehren
            for tc in tool_calls:
                fn_name = tc["function"]["name"]
                if fn_name == "finish_investigation":
                    continue
                try:
                    fn_args = json.loads(tc["function"]["arguments"])
                    result_text = execute_tool(db, post, fn_name, fn_args)
                except Exception as exc:
                    result_text = f"Fehler: {exc}"
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id", fn_name),
                    "content": result_text,
                })

        fallback = {"relevant": True, "note": "Schritt-Limit erreicht.", "steps_taken": MAX_STEPS}
        _persist(db, post, fallback)
        return fallback

    except Exception as exc:
        import httpx
        if isinstance(exc, httpx.TransportError):
            # Verbindung/Timeout: NICHT als untersucht markieren, sonst wird der Post nie mehr geprueft
            raise AgentUnavailable(f"{settings.ollama_base_url}: {type(exc).__name__}: {exc}") from exc
        logger.exception("Agent-Fehler fuer Post %s", post.id)
        fallback = {"relevant": True, "note": "Agent-Fehler.", "steps_taken": 0}
        _persist(db, post, fallback)
        return fallback


def _persist(db: Session, post: Post, result: dict) -> None:
    post.agent_reviewed_at = datetime.now(timezone.utc)
    post.agent_relevant = result.get("relevant")
    post.agent_note = result.get("note")
    post.agent_steps_taken = result.get("steps_taken")
    db.commit()


def investigate_pending(db: Session, limit: int = 50, max_seconds: Optional[float] = None,
                        only_ids: Optional[list] = None, escalated_only: bool = False) -> int:
    """Offene Posts untersuchen, aber hoechstens max_seconds lang (AGENT_TIME_BUDGET_SECONDS, Standard 900).
    Der stuendliche Job hat 50 Minuten; ein Rueckstand wird so ueber mehrere Laeufe abgearbeitet,
    statt den ganzen Job in die Zeitueberschreitung zu treiben."""
    import os
    import time
    if max_seconds is None:
        try:
            max_seconds = float(os.environ.get("AGENT_TIME_BUDGET_SECONDS", "900"))
        except ValueError:
            max_seconds = 900.0
    deadline = time.monotonic() + max_seconds
    q = (select(Post)
         .where(Post.is_filtered_out.is_(False))
         .where(Post.agent_reviewed_at.is_(None)))
    if only_ids is not None or escalated_only:
        # nur die von der Vorpruefung eskalierten Posts (Warteschlange agent_steps_taken = -1), neueste zuerst
        from app.agent.triage import AWAITING_AGENT
        q = q.where(Post.agent_steps_taken == AWAITING_AGENT)
        if only_ids is not None and not escalated_only:
            if not only_ids:
                logger.info("Agent: keine eskalierten Posts")
                return 0
            q = q.where(Post.id.in_(only_ids))
        posts = list(db.scalars(q.order_by(Post.published_at.desc()).limit(limit)))
        if not posts:
            logger.info("Agent: keine eskalierten Posts")
            return 0
    else:
        posts = list(db.scalars(q.order_by(Post.published_at.asc()).limit(limit)))
    count = 0
    for post in posts:
        if time.monotonic() > deadline:
            logger.info("Agent: Zeitbudget %d s erreicht, %d Posts folgen im naechsten Lauf", max_seconds, len(posts) - count)
            break
        try:
            investigate_post(db, post, deadline=deadline)
            count += 1
        except AgentUnavailable as e:
            logger.error("Agent: Ollama nicht erreichbar (%s) -- Lauf abgebrochen, %d Posts bleiben offen. "
                         "OLLAMA_BASE_URL in der .env pruefen.", e, len(posts) - count)
            break
        except Exception:
            logger.exception("Agent-Fehler fuer Post %s", post.id)
    logger.info("Agent: %d Posts untersucht", count)
    return count

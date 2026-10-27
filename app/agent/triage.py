import json
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.llm_batch import submit_and_wait
from app.models import Post
from app.pipeline.link_follower import extract_urls

logger = logging.getLogger(__name__)

TRIAGE_SYSTEM = """\
Vorpruefung eines Posts im AfD-Monitoring. Antworte NUR als JSON (kein Markdown):
{"relevant": true/false, "escalate": true/false, "note": "2-3 Saetze"}
relevant: inhaltlich relevant? escalate: true wenn unsicher ODER primaer ein Link."""


def triage_pending(db: Session, limit: int = 300) -> dict:
    posts = list(db.scalars(
        select(Post).where(Post.is_filtered_out.is_(False)).where(Post.agent_reviewed_at.is_(None))
        .order_by(Post.published_at.asc()).limit(limit)
    ))
    if not posts:
        return {"resolved": 0, "escalated": 0}

    results = submit_and_wait([
        {"custom_id": f"triage-{i}", "model_key": "triage", "max_tokens": 200,
         "system": TRIAGE_SYSTEM, "messages": [{"role": "user", "content": f"Quelle: {p.source}:{p.channel_or_account}\nText:\n{p.text}"}]}
        for i, p in enumerate(posts)
    ])

    resolved = escalated = 0
    for i, post in enumerate(posts):
        parsed = _parse(results.get(f"triage-{i}"))
        if parsed is None or parsed.get("escalate") or extract_urls(post.text):
            escalated += 1
            continue
        post.agent_reviewed_at = datetime.now(timezone.utc)
        post.agent_relevant = parsed.get("relevant")
        post.agent_note = parsed.get("note")
        post.agent_steps_taken = 0
        resolved += 1

    db.commit()
    logger.info("Triage: %d direkt, %d eskaliert", resolved, escalated)
    return {"resolved": resolved, "escalated": escalated}


def _parse(raw) -> dict:
    if not raw:
        return None
    try:
        cleaned = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) and "relevant" in parsed else None
    except Exception:
        return None

import logging
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CandidateSource, Post
from app.pipeline.link_follower import SKIPPED_DOMAINS, _fetch

logger = logging.getLogger(__name__)

TOOLS = [
    {"name": "fetch_link", "description": "Ruft eine URL ab und liefert Volltext.",
     "input_schema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}},
    {"name": "search_similar_posts", "description": "Sucht in gesammelten Posts nach aehnlichem Inhalt.",
     "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
    {"name": "propose_candidate_source",
     "description": "Schlaegt neue oeffentliche Quelle vor -- landet nur in Review-Warteschlange.",
     "input_schema": {"type": "object", "properties": {
         "url": {"type": "string"}, "kind": {"type": "string", "enum": ["telegram","rss","tiktok","other"]},
         "reason": {"type": "string"}}, "required": ["url","kind","reason"]}},
    {"name": "finish_investigation", "description": "Schliesst die Untersuchung ab.",
     "input_schema": {"type": "object", "properties": {
         "relevant": {"type": "boolean"}, "note": {"type": "string"},
         "tags": {"type": "array", "items": {"type": "string"}}}, "required": ["relevant","note"]}},
]


def execute_tool(db: Session, post: Post, tool_name: str, tool_input: dict) -> str:
    if tool_name == "fetch_link":
        return _do_fetch(tool_input.get("url", ""))
    if tool_name == "search_similar_posts":
        return _do_search(db, tool_input.get("query", ""))
    if tool_name == "propose_candidate_source":
        return _do_propose(db, post, tool_input)
    raise ValueError(f"Unbekanntes Tool: {tool_name}")


def _do_fetch(url: str) -> str:
    if urlparse(url).netloc.lower() in SKIPPED_DOMAINS:
        return "Uebersprungen: Login-Wand."
    try:
        html = _fetch(url)
        if not html:
            return "Kein Inhalt."
        import trafilatura
        return (trafilatura.extract(html, favor_precision=True) or "Kein Text.")[:3000]
    except Exception as exc:
        return f"Fehler: {exc}"


def _do_search(db: Session, query: str) -> str:
    if not query.strip():
        return "Keine Anfrage."
    rows = db.execute(select(Post.text, Post.published_at, Post.channel_or_account).where(Post.is_filtered_out.is_(False)).where(Post.text.ilike(f"%{query}%")).limit(5)).all()
    if not rows:
        return "Keine aehnlichen Posts."
    return "\n".join(f"- [{r.published_at:%Y-%m-%d}] {r.channel_or_account}: {r.text[:200]}" for r in rows)


def _do_propose(db: Session, post: Post, tool_input: dict) -> str:
    url = tool_input.get("url", "")
    if not url:
        return "Keine URL."
    if db.scalars(select(CandidateSource).where(CandidateSource.url == url)).first():
        return "Bereits vorgeschlagen."
    kind = tool_input.get("kind", "other")
    if kind == "telegram":
        # Das Modell schlaegt gern Artikel-URLs als "telegram" vor; nur echte t.me-Kanaele behalten die Art
        from app.telegram_handles import normalize_handle
        if not normalize_handle(url):
            kind = "other"
    db.add(CandidateSource(url=url, kind=kind, reason=tool_input.get("reason",""), discovered_from_post_id=post.id))
    db.flush()
    return "Vorschlag eingetragen."

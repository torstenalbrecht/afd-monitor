import difflib
import hashlib
import io
import logging
from typing import Optional

import httpx
import trafilatura
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.llm_batch import submit_and_wait
from app.models import ProgramDocument, ProgramVersion
from app.program_sources import PROGRAM_SOURCES

logger = logging.getLogger(__name__)
USER_AGENT = "afd-monitor-programtracker/0.1"

CHANGE_SUMMARY_SYSTEM = "Fasse in 2-4 Saetzen zusammen was sich INHALTLICH im Dokument veraendert hat. Deutsch, Fliesstext."


def check_all_sources(db: Session) -> int:
    pending = []
    for source in PROGRAM_SOURCES:
        try:
            change = _check_source(db, source)
            if change:
                pending.append(change)
        except Exception:
            logger.exception("Fehler bei %s", source.url)

    if not pending:
        return 0

    needs_summary = [c for c in pending if c["diff_text"]]
    results = submit_and_wait([
        {"custom_id": f"prog-{i}", "model_key": "default", "max_tokens": 400,
         "system": CHANGE_SUMMARY_SYSTEM, "messages": [{"role": "user", "content": c["diff_text"]}]}
        for i, c in enumerate(needs_summary)
    ]) if needs_summary else {}

    summary_by_id = {needs_summary[i]["document"].id: results.get(f"prog-{i}") for i in range(len(needs_summary))}

    for change in pending:
        db.add(ProgramVersion(document_id=change["document"].id, content_hash=change["content_hash"],
                              full_text=change["text"], diff_from_previous=change["diff_text"],
                              change_summary=summary_by_id.get(change["document"].id)))
    db.commit()
    return len(pending)


def _check_source(db: Session, source) -> Optional[dict]:
    text = _fetch_and_extract(source.url)
    if not text:
        return None
    content_hash = hashlib.sha256(text.encode()).hexdigest()
    doc = db.scalars(select(ProgramDocument).where(ProgramDocument.url == source.url)).first()
    if doc is None:
        doc = ProgramDocument(level=source.level, title=source.title, url=source.url)
        db.add(doc)
        db.flush()
    latest = db.scalars(select(ProgramVersion).where(ProgramVersion.document_id == doc.id).order_by(ProgramVersion.fetched_at.desc())).first()
    if latest and latest.content_hash == content_hash:
        return None
    diff = None
    if latest:
        diff = "\n".join(difflib.unified_diff(latest.full_text.splitlines(), text.splitlines(), fromfile="alt", tofile="neu", lineterm=""))[:20_000]
    return {"document": doc, "content_hash": content_hash, "text": text, "diff_text": diff}


def _fetch_and_extract(url: str) -> Optional[str]:
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True) as client:
        r = client.get(url)
        r.raise_for_status()
        if "pdf" in r.headers.get("content-type", "") or url.lower().endswith(".pdf"):
            try:
                reader = PdfReader(io.BytesIO(r.content))
                return "\n\n".join(p.extract_text() or "" for p in reader.pages).strip() or None
            except Exception:
                return None
        return trafilatura.extract(r.text, favor_precision=True)

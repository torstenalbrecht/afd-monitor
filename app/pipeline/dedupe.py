import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.collectors.base import RawItem
from app.models import Post
from app.pipeline.filters import matched_keywords

logger = logging.getLogger(__name__)

# Zeilen je INSERT. PostgreSQL erlaubt hoechstens 65535 Parameter pro Anweisung (14 Spalten je Zeile).
BATCH_ROWS = 500


def persist_items(db: Session, items: list) -> int:
    if not items:
        return 0
    from app import umfeld
    try:
        lookup = umfeld.category_lookup(db)     # Telegram/TikTok: Kanalname == Handle
    except Exception:
        db.rollback()
        lookup = {}
    rows = []
    for item in items:
        keywords = matched_keywords(item)
        category = getattr(item, "category", None) or lookup.get((item.source, item.channel_or_account))
        # Hash ueber den VOLLEN Text (Dedupe bleibt stabil), gespeichert wird bei Umfeld-Medien nur der Anriss
        full_text = item.text
        stored_text = umfeld.truncate(full_text) if category == umfeld.UMFELD else full_text
        rows.append({
            "source": item.source, "source_id": item.source_id,
            "channel_or_account": item.channel_or_account,
            "bundesland": item.bundesland,
            "author_display_name": item.author_display_name,
            "text": stored_text, "url": item.url, "category": category,
            "published_at": item.published_at,
            "content_hash": Post.make_content_hash(item.source, item.channel_or_account, full_text),
            "matched_keywords": ",".join(keywords) if keywords else None,
            "is_filtered_out": len(keywords) == 0,
        })
    # RETURNING statt rowcount: bei mehrzeiligem INSERT ... ON CONFLICT liefert der Treiber rowcount=-1.
    # In Paketen, sonst sprengt ein grosser Lauf (z. B. Telegram nach einem Ausfall) die Parametergrenze.
    inserted = 0
    for i in range(0, len(rows), BATCH_ROWS):
        stmt = (insert(Post).values(rows[i:i + BATCH_ROWS])
                .on_conflict_do_nothing(index_elements=["content_hash"]).returning(Post.id))
        inserted += len(db.execute(stmt).fetchall())
        db.commit()
    logger.info("Dedupe: %d/%d neu gespeichert", inserted, len(rows))
    return inserted


# Compat-Alias fuer Tests
def is_duplicate(db: Session, item) -> bool:
    """Prueft ob ein RawItem bereits in der DB existiert."""
    from app.models import Post
    content_hash = Post.make_content_hash(item.source, item.channel_or_account, item.text)
    return db.scalars(
        select(Post).where(Post.content_hash == content_hash)
    ).first() is not None

"""Kategorie "Umfeld-Medium": Medien aus dem AfD-Umfeld (z. B. Compact), die KEINE Kanaele der Partei sind.

Wirkung:
- Kanaele (MonitoredChannel.category) und Posts (Post.category) werden gekennzeichnet.
- Texte werden auf Anriss-Laenge gekuerzt (Urheberrecht, keine Volltext-Weiterverbreitung).
- Die Zusammenfassung stellt Umfeld-Beitraege nicht als Aussage der Partei dar.

Bestehende Beitraege nachtraeglich kennzeichnen:
    python -m app.umfeld [--dry-run] [--shorten]
"""
import logging
from urllib.parse import urlparse

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

UMFELD = "umfeld"
PARTEI = "partei"
LABEL = "Umfeld-Medium"
CATEGORIES = (PARTEI, UMFELD)
MAX_CHARS = 600

# Feed-Hosts, an denen man Beitraege NICHT eindeutig einem Medium zuordnen kann
GENERIC_HOSTS = frozenset({
    "feeds.feedburner.com", "feedburner.com", "news.google.com", "medium.com", "rsshub.app",
    "youtube.com", "youtu.be", "t.me", "twitter.com", "x.com", "facebook.com", "reddit.com",
})


def clean_category(value: str) -> str:
    value = (value or "").strip().lower()
    return value if value in CATEGORIES else PARTEI


def truncate(text: str, n: int = MAX_CHARS) -> str:
    text = text or ""
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def feed_host(feed_url: str):
    """'https://www.compact-online.de/feed/' -> 'compact-online.de' (None bei Sammel-Hosts)."""
    try:
        host = (urlparse(feed_url).hostname or "").lower()
    except ValueError:
        return None
    host = host[4:] if host.startswith("www.") else host
    return None if not host or host in GENERIC_HOSTS else host


def category_lookup(db: Session) -> dict:
    """{(kind, handle): 'umfeld'} fuer alle aktiven Umfeld-Kanaele."""
    from app.models import MonitoredChannel
    rows = db.execute(select(MonitoredChannel.kind, MonitoredChannel.handle)
                      .where(MonitoredChannel.category == UMFELD)
                      .where(MonitoredChannel.active.is_(True))).all()
    return {(k, h): UMFELD for k, h in rows}


def _post_filter(ch):
    """SQL-Bedingung: welche Posts gehoeren zu diesem Kanal? None = nicht zuordenbar."""
    from app.models import Post
    if ch.kind in ("telegram", "tiktok"):
        return (Post.source == ch.kind) & (Post.channel_or_account == ch.handle)
    if ch.kind == "rss":
        host = feed_host(ch.handle)
        if not host:
            return None
        return (Post.source == "rss") & or_(Post.url.ilike(f"%://{host}/%"), Post.url.ilike(f"%.{host}/%"))
    return None


def apply_channel_category(db: Session, ch, shorten: bool = False, dry_run: bool = False) -> int:
    """Setzt die Kategorie des Kanals auf seine bereits gespeicherten Posts (Umfeld: markieren, Partei: zuruecknehmen)."""
    from app.models import Post
    cond = _post_filter(ch)
    if cond is None:
        logger.warning("Kanal %s:%s: Posts nicht zuordenbar (Sammel-Host?) -- nur neue Posts werden gekennzeichnet",
                       ch.kind, ch.handle)
        return 0
    if ch.category == UMFELD:
        cond = cond & (Post.category.is_distinct_from(UMFELD))
        value = UMFELD
    else:
        cond = cond & (Post.category == UMFELD)
        value = None
    n = len(db.execute(select(Post.id).where(cond)).all())
    if dry_run or n == 0:
        return n
    db.execute(update(Post).where(cond).values(category=value))
    if shorten and ch.category == UMFELD:
        long_ = db.execute(select(Post.id, Post.text).where(_post_filter(ch)).where(Post.category == UMFELD)).all()
        for pid, txt in long_:
            if txt and len(txt) > MAX_CHARS:
                db.execute(update(Post).where(Post.id == pid).values(text=truncate(txt)))
    db.commit()
    return n


if __name__ == "__main__":
    import argparse
    from app.db import SessionLocal
    from app.models import MonitoredChannel
    ap = argparse.ArgumentParser(description="Bestehende Posts der Umfeld-Kanaele kennzeichnen")
    ap.add_argument("--dry-run", action="store_true", help="nur zaehlen")
    ap.add_argument("--shorten", action="store_true",
                    help="bereits gespeicherte Texte auf Anriss-Laenge kuerzen (NICHT umkehrbar)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    with SessionLocal() as db:
        chans = list(db.scalars(select(MonitoredChannel).where(MonitoredChannel.category == UMFELD)))
        if not chans:
            print("Keine Kanaele mit Kategorie 'umfeld' (Admin -> Kanaele -> bearbeiten).")
        for ch in chans:
            n = apply_channel_category(db, ch, shorten=a.shorten, dry_run=a.dry_run)
            print(f"{ch.kind}:{ch.handle}: {n} Posts {'wuerden gekennzeichnet' if a.dry_run else 'gekennzeichnet'}")

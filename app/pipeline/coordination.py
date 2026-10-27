"""Koordinations-Erkennung.

Erkennt wenn mehrere Kanaele denselben oder sehr aehnlichen Text
innerhalb eines Zeitfensters posten -- Indikator fuer koordinierte Kampagnen.

Methode:
1. Normalisierung: Whitespace, Gross/Kleinschreibung, URLs entfernen
2. Hash des normalisierten Texts
3. Wenn derselbe Hash in >1 Quellen innerhalb von 24h erscheint → Cluster
4. Ab 3 Quellen: Alert

Keine KI noetig -- reine String-Matching-Logik.
"""
import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import CoordinationCluster, Post

logger = logging.getLogger(__name__)

# Zeitfenster fuer Koordinations-Erkennung
WINDOW_HOURS = 24

# Ab wie vielen verschiedenen Quellen ist es ein Alert?
ALERT_SOURCE_THRESHOLD = 3

# Minimale Textlaenge (kurze Posts ignorieren)
MIN_TEXT_LENGTH = 80


def normalize_text(text_raw: str) -> str:
    """Normalisiert Text fuer Hash-Vergleich."""
    t = text_raw.lower().strip()
    # URLs entfernen
    t = re.sub(r"https?://\S+", "", t)
    # Whitespace normalisieren
    t = re.sub(r"\s+", " ", t).strip()
    # Emojis und Sonderzeichen entfernen (nur Buchstaben, Ziffern, Leerzeichen)
    t = re.sub(r"[^\w\s]", "", t, flags=re.UNICODE)
    return t


def content_hash(text_raw: str) -> str:
    normalized = normalize_text(text_raw)
    return hashlib.sha256(normalized.encode()).hexdigest()


def detect_coordination(db: Session, lookback_hours: int = WINDOW_HOURS) -> int:
    """Erkennt koordinierte Posts im angegebenen Zeitfenster."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)

    # Posts im Zeitfenster laden
    posts = list(db.scalars(
        select(Post)
        .where(Post.is_filtered_out.is_(False))
        .where(Post.published_at >= cutoff)
        .where(Post.text.isnot(None))
        .order_by(Post.published_at.asc())
    ))
    logger.info("Koordination: %d Posts im Zeitfenster analysiert", len(posts))

    # Nach Hash gruppieren
    hash_groups: dict = {}
    for post in posts:
        if len(post.text or "") < MIN_TEXT_LENGTH:
            continue
        h = content_hash(post.text)
        if h not in hash_groups:
            hash_groups[h] = []
        hash_groups[h].append(post)

    # Nur Gruppen mit mehreren Posts und mehreren Quellen
    clusters_found = 0
    for h, group in hash_groups.items():
        if len(group) < 2:
            continue

        sources = {f"{p.source}:{p.channel_or_account}" for p in group}
        if len(sources) < 2:
            continue  # Selber Kanal postet mehrfach -- kein Koordinationsindiz

        # Bereits bekannter Cluster?
        existing = db.scalars(
            select(CoordinationCluster)
            .where(CoordinationCluster.content_hash == h)
        ).first()

        first_seen = min(p.published_at for p in group)
        last_seen = max(p.published_at for p in group)
        is_alert = len(sources) >= ALERT_SOURCE_THRESHOLD

        if existing:
            # Aktualisieren
            existing.last_seen_at = last_seen
            existing.post_count = len(group)
            existing.source_count = len(sources)
            existing.is_alert = is_alert
            if is_alert and not existing.alert_reason:
                existing.alert_reason = (
                    f"{len(sources)} verschiedene Quellen innerhalb von "
                    f"{lookback_hours}h: {', '.join(sorted(sources)[:5])}"
                )
        else:
            # Neuen Cluster anlegen
            cluster = CoordinationCluster(
                content_hash=h,
                first_seen_at=first_seen,
                last_seen_at=last_seen,
                post_count=len(group),
                source_count=len(sources),
                sample_text=group[0].text[:500],
                is_alert=is_alert,
                alert_reason=(
                    f"{len(sources)} verschiedene Quellen: "
                    f"{', '.join(sorted(sources)[:5])}"
                ) if is_alert else None,
            )
            db.add(cluster)
            clusters_found += 1

            if is_alert:
                logger.warning(
                    "KOORDINATIONS-ALERT: '%s...' in %d Quellen",
                    group[0].text[:80], len(sources)
                )

    db.commit()
    logger.info("Koordination: %d neue Cluster erkannt", clusters_found)
    return clusters_found


def get_active_clusters(db: Session, limit: int = 50, alerts_only: bool = False) -> list:
    """Gibt aktive Koordinations-Cluster zurueck."""
    stmt = select(CoordinationCluster).order_by(
        CoordinationCluster.is_alert.desc(),
        CoordinationCluster.source_count.desc(),
        CoordinationCluster.last_seen_at.desc(),
    ).limit(limit)
    if alerts_only:
        stmt = stmt.where(CoordinationCluster.is_alert.is_(True))
    return list(db.scalars(stmt))

# In .env konfigurieren:
# YOUTUBE_API_KEY=AIzaxxxxxxxxxxxxxxxxxxxxxxxxxxxx

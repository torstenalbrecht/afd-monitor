"""Daten fuer die Kacheln der Startseite. Jede Kachel ist einzeln abgesichert:
faellt eine Abfrage aus (z.B. Tabelle fehlt), fehlt nur diese Kachel."""
import logging
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import DailySummary, Demonstration, Post

logger = logging.getLogger(__name__)
_BERLIN = ZoneInfo("Europe/Berlin")


def excerpt(md: str, n: int = 260) -> str:
    """Markdown-Text auf einen lesbaren Kurzauszug reduzieren."""
    t = re.sub(r"```.*?```", " ", md or "", flags=re.S)
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)       # Links -> Linktext
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)     # Ueberschriften
    t = re.sub(r"[*_`>]+", "", t)
    t = re.sub(r"^\s*[-+]\s+", "", t, flags=re.M)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) <= n:
        return t
    return t[:n].rsplit(" ", 1)[0].rstrip(",;:.") + " …"


def _safe(db: Session, fn):
    try:
        return fn()
    except Exception:
        logger.exception("Startseiten-Kachel fehlgeschlagen")
        db.rollback()
        return None


def home_tiles(db: Session) -> dict:
    now = datetime.now(timezone.utc)

    def summary():
        s = db.scalars(
            select(DailySummary).where(DailySummary.bundesland.is_(None))
            .order_by(DailySummary.summary_date.desc()).limit(1)
        ).first() or db.scalars(
            select(DailySummary).order_by(DailySummary.summary_date.desc()).limit(1)
        ).first()
        if not s:
            return None
        return {"date": s.summary_date, "count": s.post_count, "text": excerpt(s.summary_text)}

    def today():
        since = now - timedelta(hours=24)
        posts = db.scalar(
            select(func.count(Post.id)).where(Post.is_filtered_out.is_(False)).where(Post.published_at >= since)
        ) or 0
        rows = db.execute(text("""
            SELECT trim(kw) AS kw, COUNT(*) AS n
            FROM posts, unnest(string_to_array(matched_keywords, ',')) AS kw
            WHERE is_filtered_out = false AND published_at >= :since AND matched_keywords IS NOT NULL
            GROUP BY 1 ORDER BY n DESC LIMIT 5
        """), {"since": since}).all()
        return {"posts": posts, "keywords": [{"kw": r.kw, "n": r.n} for r in rows if r.kw]}

    def checks():
        rows = db.execute(text("""
            SELECT titel, quelle, url, bewertung FROM faktenchecks
            ORDER BY published_at DESC NULLS LAST LIMIT 3
        """)).all()
        return [{"titel": r.titel, "quelle": r.quelle, "url": r.url, "bewertung": r.bewertung} for r in rows]

    def demos():
        since = now - timedelta(hours=3)
        rows = db.scalars(
            select(Demonstration).where(Demonstration.status == "approved")
            .where(Demonstration.starts_at >= since).order_by(Demonstration.starts_at).limit(3)
        ).all()
        out = []
        for d in rows:
            local = d.starts_at.astimezone(_BERLIN)
            out.append({"title": d.title, "city": d.city,
                        "when": local.strftime("%d.%m. %H:%M")})
        return out

    return {
        "summary": _safe(db, summary),
        "today": _safe(db, today),
        "checks": _safe(db, checks) or [],
        "demos": _safe(db, demos) or [],
    }

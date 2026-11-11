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

# Stichwoerter, die auf der Startseite nichts ueber das Thema aussagen:
# Suchbegriffe, die (fast) jeder Post traegt, und Etiketten, die die Collectoren
# selbst vergeben (Quelle, Parlament, Bundesland). In der Datenbank bleiben sie
# erhalten, nur "Themen heute" blendet sie aus.
KEYWORD_STOP = frozenset({
    # Suchbegriffe aus FILTER_KEYWORDS
    "afd", "alternative fuer deutschland", "alternative für deutschland",
    # Etiketten der Collectoren
    "presse", "medien", "bundestag", "landtag", "plenar", "drucksache",
    "rede", "antrag", "kleine anfrage", "grosse anfrage", "große anfrage",
    "spenden", "finanzen", "lobbyregister", "transparenz",
    # Bundeslaender (landtag_collector haengt den Namen an)
    "baden-württemberg", "baden-wuerttemberg", "bayern", "berlin", "brandenburg",
    "bremen", "hamburg", "hessen", "mecklenburg-vorpommern", "niedersachsen",
    "nordrhein-westfalen", "rheinland-pfalz", "saarland", "sachsen",
    "sachsen-anhalt", "schleswig-holstein", "thüringen", "thueringen",
})

# Faktencheck-Quellen, die nicht mehr ausgewertet werden (alte Eintraege ausblenden)
_CHECK_SOURCES_OFF = ("gadmo", "dpa", "afp", "br24")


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


def topic_keywords(rows, limit: int = 6) -> list:
    """Stichwort-Zaehlung ohne Stoppwoerter, hoechstens `limit` Eintraege."""
    out = []
    for kw, n in rows:
        k = (kw or "").strip().lower()
        if not k or k in KEYWORD_STOP:
            continue
        out.append({"kw": k, "n": n})
        if len(out) >= limit:
            break
    return out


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
        # gleiche Zahl wie in der Liste der Tagesauswertungen
        return {"date": s.summary_date, "count": s.total_count or s.post_count,
                "text": excerpt(s.summary_text, 320)}

    def today():
        since = now - timedelta(hours=24)
        posts = db.scalar(
            select(func.count(Post.id)).where(Post.is_filtered_out.is_(False)).where(Post.published_at >= since)
        ) or 0
        rows = db.execute(text("""
            SELECT lower(trim(kw)) AS kw, COUNT(*) AS n
            FROM posts, unnest(string_to_array(matched_keywords, ',')) AS kw
            WHERE is_filtered_out = false AND published_at >= :since AND matched_keywords IS NOT NULL
            GROUP BY 1 ORDER BY n DESC LIMIT 40
        """), {"since": since}).all()
        return {"posts": posts, "keywords": topic_keywords((r.kw, r.n) for r in rows)}

    def checks():
        rows = db.execute(text("""
            SELECT titel, quelle, url, bewertung FROM faktenchecks
            WHERE lower(coalesce(quelle, '')) <> ALL(:off)
            ORDER BY published_at DESC NULLS LAST LIMIT 3
        """), {"off": list(_CHECK_SOURCES_OFF)}).all()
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

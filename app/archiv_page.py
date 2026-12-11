"""Oeffentliche Seite /archiv: archivierte Beitraege mit Screenshot-Hinweis, Kopie bei archive.org und Loeschungen.

Ersetzt die fruehere Route in app/main.py. Einbinden in main.py:
    from app import archiv_page as _archiv_page  # noqa: E402
    app.include_router(_archiv_page.init(templates))
"""
import re
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import text

import app.db as _db

router = APIRouter()
_templates: Optional[Jinja2Templates] = None

PER_PAGE = 25
FILTERS = {
    "": ("Alle", "1=1"),
    "wayback": ("Mit Kopie bei archive.org", "pa.archive_org_url LIKE 'https://web.archive.org/web/%'"),
    "deleted": ("Gelöscht", "pa.is_deleted = true"),
}
SOURCE_LABEL = {"telegram": "Telegram", "rss": "Web/X", "tiktok": "TikTok", "youtube": "YouTube", "x": "X",
                "twitter": "X", "presse": "Presse", "bundestag": "Bundestag", "bundestag_dip": "Bundestag (DIP)"}
SNAPSHOT_RE = re.compile(r"^https://web\.archive\.org/web/\d{8,14}/")
SOURCE_RE = re.compile(r"^[a-z_]{1,32}$")


def init(templates: Jinja2Templates) -> APIRouter:
    global _templates
    _templates = templates
    return router


def snapshot(url: Optional[str]) -> Optional[str]:
    """Nur feste Schnappschuss-Links zeigen (keine Sammel- oder Platzhalter-Links)."""
    return url if url and SNAPSHOT_RE.match(url) else None


def source_label(src: str) -> str:
    if src.startswith("landtag_"):
        return f"Landtag {src[8:].upper()}"
    return SOURCE_LABEL.get(src, src)


def _when(v) -> Optional[datetime]:
    if v is None or isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v)[:19])
    except ValueError:
        return None


@router.get("/archiv", response_class=HTMLResponse)
def archiv(request: Request, filter: str = "", quelle: str = "", page: int = 1):
    if filter not in FILTERS:
        filter = ""
    if quelle and not SOURCE_RE.match(quelle):
        quelle = ""
    page = max(1, page)
    where = FILTERS[filter][1] + (" AND p.source = :quelle" if quelle else "")
    params = {"quelle": quelle} if quelle else {}
    db = _db.SessionLocal()
    try:
        total = db.execute(text(f"SELECT COUNT(*) FROM post_archives pa JOIN posts p ON p.id = pa.post_id "
                                f"WHERE {where}"), params).scalar() or 0
        counts = db.execute(text("""
            SELECT COUNT(*),
                   SUM(CASE WHEN archive_org_url LIKE 'https://web.archive.org/web/%' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN wayback_job IS NOT NULL THEN 1 ELSE 0 END),
                   SUM(CASE WHEN is_deleted THEN 1 ELSE 0 END)
            FROM post_archives""")).first()
        sources = [r[0] for r in db.execute(text(
            "SELECT p.source FROM post_archives pa JOIN posts p ON p.id = pa.post_id "
            "GROUP BY p.source ORDER BY COUNT(*) DESC LIMIT 12"))]
        rows = db.execute(text(f"""
            SELECT pa.archived_at, pa.original_url, pa.archive_org_url, pa.wayback_job, pa.screenshot_path,
                   pa.is_deleted, pa.deletion_detected_at, p.source, p.channel_or_account, p.text, p.published_at
            FROM post_archives pa JOIN posts p ON p.id = pa.post_id
            WHERE {where}
            ORDER BY pa.is_deleted DESC, COALESCE(pa.deletion_detected_at, pa.archived_at) DESC
            LIMIT :limit OFFSET :offset
        """) if filter == "deleted" else text(f"""
            SELECT pa.archived_at, pa.original_url, pa.archive_org_url, pa.wayback_job, pa.screenshot_path,
                   pa.is_deleted, pa.deletion_detected_at, p.source, p.channel_or_account, p.text, p.published_at
            FROM post_archives pa JOIN posts p ON p.id = pa.post_id
            WHERE {where}
            ORDER BY pa.archived_at DESC
            LIMIT :limit OFFSET :offset
        """), {**params, "limit": PER_PAGE, "offset": (page - 1) * PER_PAGE}).fetchall()
    finally:
        db.close()
    items = [{
        "archived_at": _when(r[0]), "original_url": r[1], "wayback": snapshot(r[2]), "pending": bool(r[3]) and not r[2],
        "screenshot": bool(r[4]), "deleted": bool(r[5]), "deleted_at": _when(r[6]), "source": r[7],
        "source_label": source_label(r[7] or ""), "channel": r[8] or "", "text": r[9] or "", "published_at": _when(r[10]),
    } for r in rows]
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    return _templates.TemplateResponse(request, "archiv.html", {
        "items": items, "total": total, "page": min(page, pages), "pages": pages, "filter": filter, "quelle": quelle,
        "filters": [(k, v[0]) for k, v in FILTERS.items()],
        "sources": [(s, source_label(s)) for s in sources],
        "count_all": counts[0] or 0, "count_wayback": counts[1] or 0, "count_pending": counts[2] or 0,
        "count_deleted": counts[3] or 0,
    })

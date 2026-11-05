"""Landing-Pages je Bundesland (/bundesland/<slug>) und je Thema (/thema/<slug>).

Sie buendeln, was der Monitor zu einer Region oder einem Stichwort weiss, und sind gut auffindbar
(z. B. Suche nach "AfD Sachsen Telegram"). Nur Lesen, 15 Minuten zwischengespeichert.
"""
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.stats_public import BUNDESLAND_NAME, GROUPS, _as_day, _cached, _safe, source_group

THEME_MIN_POSTS = 5          # ein Thema bekommt erst ab so vielen Beitraegen (90 Tage) eine Seite
THEME_INDEX_SIZE = 40


def _slugify(name: str) -> str:
    s = name.lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


LAND_BY_SLUG = {_slugify(name): (code, name) for code, name in BUNDESLAND_NAME.items()}
SLUG_BY_CODE = {code: slug for slug, (code, _n) in LAND_BY_SLUG.items()}


def theme_slug(keyword: str) -> str:
    return _slugify(keyword)


# ── gemeinsame Bausteine ─────────────────────────────────────────────────────

def _timeline(db: Session, cond, days: int = 90) -> dict:
    from sqlalchemy import case
    from app.models import Post
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    is_x = case((Post.url.contains("/status/"), 1), else_=0)
    rows = db.execute(select(func.date(Post.published_at), Post.source, is_x, func.count(Post.id))
                      .where(Post.is_filtered_out.is_(False), Post.published_at >= since, *cond)
                      .group_by(func.date(Post.published_at), Post.source, is_x)).all()
    per_day = defaultdict(Counter)
    for d, src, x, n in rows:
        per_day[_as_day(d)][source_group(src, bool(x))] += n
    start = since.date()
    days_list = [start + timedelta(days=i) for i in range((now.date() - start).days + 1)]
    series = {g: [per_day[d][g] for d in days_list] for g in GROUPS}
    return {"labels": [d.isoformat() for d in days_list], "series": {g: v for g, v in series.items() if any(v)}}


def _counts(db: Session, cond) -> dict:
    from app.models import Post
    now = datetime.now(timezone.utc)
    base = (Post.is_filtered_out.is_(False), *cond)
    return {
        "d7": db.scalar(select(func.count(Post.id)).where(*base, Post.published_at >= now - timedelta(days=7))) or 0,
        "d30": db.scalar(select(func.count(Post.id)).where(*base, Post.published_at >= now - timedelta(days=30))) or 0,
        "prev7": db.scalar(select(func.count(Post.id)).where(*base, Post.published_at >= now - timedelta(days=14),
                                                             Post.published_at < now - timedelta(days=7))) or 0,
    }


def _top_channels(db: Session, cond, limit: int = 10) -> list:
    from app.models import Post
    since = datetime.now(timezone.utc) - timedelta(days=30)
    return db.execute(select(Post.channel_or_account, Post.source, func.count(Post.id))
                      .where(Post.is_filtered_out.is_(False), Post.published_at >= since, *cond)
                      .group_by(Post.channel_or_account, Post.source)
                      .order_by(func.count(Post.id).desc()).limit(limit)).all()


def _keywords(db: Session, cond, limit: int = 15, skip: str = "") -> list:
    from app.models import Post
    since = datetime.now(timezone.utc) - timedelta(days=30)
    kw = Counter()
    for (mk,) in db.execute(select(Post.matched_keywords)
                            .where(Post.is_filtered_out.is_(False), Post.published_at >= since,
                                   Post.matched_keywords.is_not(None), *cond).limit(30000)):
        kw.update(k.strip().lower() for k in (mk or "").split(",") if k.strip() and k.strip().lower() != skip)
    return [(k, n, theme_slug(k)) for k, n in kw.most_common(limit)]


def _recent(db: Session, cond, limit: int = 15) -> list:
    from app.models import Post
    return list(db.scalars(select(Post).where(Post.is_filtered_out.is_(False), *cond)
                           .order_by(Post.published_at.desc()).limit(limit)))


# ── Bundesland ───────────────────────────────────────────────────────────────

def land_page(db: Session, slug: str) -> Optional[dict]:
    if slug not in LAND_BY_SLUG:
        return None
    return _cached(("land", slug), lambda: _land_page(db, slug))


def _land_page(db: Session, slug: str) -> dict:
    from app.models import CouncilPaper, DailySummary, MonitoredChannel, Post
    code, name = LAND_BY_SLUG[slug]
    cond = (Post.bundesland == code,)
    since30 = datetime.now(timezone.utc) - timedelta(days=30)
    channels = _safe(db, lambda: db.scalar(select(func.count(MonitoredChannel.id)).where(
        MonitoredChannel.active.is_(True), MonitoredChannel.bundesland == code)), 0)
    council = _safe(db, lambda: db.scalar(select(func.count(CouncilPaper.id)).where(
        CouncilPaper.bundesland == code, CouncilPaper.first_seen >= since30)), 0)
    council_recent = _safe(db, lambda: list(db.scalars(select(CouncilPaper).where(CouncilPaper.bundesland == code)
                                                      .order_by(CouncilPaper.paper_date.desc().nullslast()).limit(5))), [])
    summary = _safe(db, lambda: db.scalars(select(DailySummary).where(DailySummary.bundesland == code)
                                           .order_by(DailySummary.summary_date.desc())).first())
    return {"code": code, "name": name, "slug": slug, "counts": _counts(db, cond), "channels": channels,
            "council": council, "council_recent": council_recent, "summary": summary,
            "timeline": _timeline(db, cond), "top_channels": _top_channels(db, cond),
            "keywords": _keywords(db, cond), "recent": _recent(db, cond),
            "generated_at": datetime.now(timezone.utc)}


def land_index(db: Session) -> list:
    def build():
        from app.models import Post
        since = datetime.now(timezone.utc) - timedelta(days=30)
        n = dict(db.execute(select(Post.bundesland, func.count(Post.id))
                            .where(Post.is_filtered_out.is_(False), Post.published_at >= since,
                                   Post.bundesland.is_not(None)).group_by(Post.bundesland)).all())
        rows = [(slug, name, n.get(code, 0)) for slug, (code, name) in LAND_BY_SLUG.items()]
        return sorted(rows, key=lambda r: r[1])
    return _cached(("land-index",), build)


# ── Thema ────────────────────────────────────────────────────────────────────

def themes(db: Session) -> dict:
    """slug -> (Stichwort, Anzahl 90 Tage) fuer alle Stichwoerter mit genug Beitraegen."""
    def build():
        from app.models import Post
        since = datetime.now(timezone.utc) - timedelta(days=90)
        kw = Counter()
        for (mk,) in db.execute(select(Post.matched_keywords).where(
                Post.is_filtered_out.is_(False), Post.published_at >= since,
                Post.matched_keywords.is_not(None)).limit(100000)):
            kw.update(k.strip().lower() for k in (mk or "").split(",") if k.strip())
        out = {}
        for k, n in kw.most_common():
            if n < THEME_MIN_POSTS:
                break
            s = theme_slug(k)
            if s and s not in out:
                out[s] = (k, n)
        return out
    return _cached(("themes",), build)


def theme_page(db: Session, slug: str) -> Optional[dict]:
    t = themes(db).get(slug)
    if not t:
        return None
    return _cached(("theme", slug), lambda: _theme_page(db, slug, t[0]))


def _theme_page(db: Session, slug: str, keyword: str) -> dict:
    from app.models import Post
    # Stichwort in der kommagetrennten Liste: exakter Treffer an Anfang, Mitte oder Ende
    k = keyword.replace("%", "").replace("_", "")
    cond = ((Post.matched_keywords == k) | Post.matched_keywords.like(f"{k},%")
            | Post.matched_keywords.like(f"%,{k}") | Post.matched_keywords.like(f"%,{k},%"),)
    since30 = datetime.now(timezone.utc) - timedelta(days=30)
    regions = db.execute(select(Post.bundesland, func.count(Post.id))
                         .where(Post.is_filtered_out.is_(False), Post.published_at >= since30,
                                Post.bundesland.is_not(None), *cond).group_by(Post.bundesland)).all()
    fc = _safe(db, lambda: db.execute(
        text("SELECT titel, url, quelle, published_at FROM faktenchecks "
                                      "WHERE lower(titel) LIKE :k OR lower(keywords) LIKE :k "
                                      "ORDER BY published_at DESC NULLS LAST LIMIT 5"),
        {"k": f"%{k.lower()}%"}).all(), []) or []
    return {"keyword": keyword, "slug": slug, "counts": _counts(db, cond), "timeline": _timeline(db, cond),
            "top_channels": _top_channels(db, cond),
            "regions": sorted(((BUNDESLAND_NAME.get(c, c), n, SLUG_BY_CODE.get(c)) for c, n in regions if c),
                              key=lambda r: -r[1]),
            "related": _keywords(db, cond, limit=12, skip=keyword.lower()), "recent": _recent(db, cond),
            "faktenchecks": fc, "generated_at": datetime.now(timezone.utc)}

"""Zahlen fuer die oeffentliche Seite /statistik und die Betriebsseite /admin/daten (nur Lesen).

Alle Abfragen zaehlen nur, was ohnehin oeffentlich im Monitor steht (keine gefilterten Beitraege),
und werden 15 Minuten im Prozess zwischengespeichert, damit die Seite die Datenbank nicht belastet.
"""
import logging
import threading
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import case, func, select, text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

CACHE_TTL = 15 * 60
_cache: dict = {}
_lock = threading.Lock()

# Quellen zu lesbaren Gruppen zusammenfassen (Reihenfolge = Legende)
GROUPS = ("Telegram", "X", "Websites", "TikTok/YouTube", "Parlamente", "Presse")


def source_group(source: str, is_x: bool) -> str:
    s = (source or "").lower()
    if s == "telegram":
        return "Telegram"
    if is_x:
        return "X"
    if s in ("tiktok", "youtube"):
        return "TikTok/YouTube"
    if s.startswith(("bundestag", "landtag", "plenar", "dip")):
        return "Parlamente"
    if s == "presse":
        return "Presse"
    return "Websites"


BUNDESLAND_NAME = {
    "BW": "Baden-Württemberg", "BY": "Bayern", "BE": "Berlin", "BB": "Brandenburg", "HB": "Bremen", "HH": "Hamburg",
    "HE": "Hessen", "MV": "Mecklenburg-Vorpommern", "NI": "Niedersachsen", "NW": "Nordrhein-Westfalen",
    "RP": "Rheinland-Pfalz", "SL": "Saarland", "SN": "Sachsen", "ST": "Sachsen-Anhalt", "SH": "Schleswig-Holstein",
    "TH": "Thüringen",
}


def _cached(key, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
        val = fn()
        _cache[key] = (time.time(), val)
        return val


def _safe(db: Session, fn, default=None):
    """Fehlt eine Tabelle (z. B. Faktenchecks noch nie gelaufen), bleibt der Abschnitt leer statt die Seite zu kippen."""
    try:
        return fn()
    except Exception as exc:
        logger.warning("Statistik: Abfrage fehlgeschlagen: %s", str(exc).splitlines()[0][:200])
        db.rollback()
        return default


def _as_day(v):
    if isinstance(v, date):
        return v if not isinstance(v, datetime) else v.date()
    return date.fromisoformat(str(v)[:10])


# ── Oeffentliche Statistik ───────────────────────────────────────────────────

def public_stats(db: Session, days: int = 90) -> dict:
    return _cached(("public", days), lambda: _public_stats(db, days))


def _public_stats(db: Session, days: int) -> dict:
    from app.models import AwPoll, CoordinationCluster, CouncilPaper, MetaAd, MonitoredChannel, Post

    now = datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    since30 = now - timedelta(days=30)
    visible = Post.is_filtered_out.is_(False)
    is_x = case((Post.url.contains("/status/"), 1), else_=0)

    total = db.scalar(select(func.count(Post.id)).where(visible)) or 0
    first = db.scalar(select(func.min(Post.published_at)).where(visible))
    last30 = db.scalar(select(func.count(Post.id)).where(visible, Post.published_at >= since30)) or 0
    umfeld30 = db.scalar(select(func.count(Post.id)).where(visible, Post.published_at >= since30,
                                                           Post.category == "umfeld")) or 0
    channels = _safe(db, lambda: db.scalar(select(func.count(MonitoredChannel.id))
                                           .where(MonitoredChannel.active.is_(True))), 0)

    # Posts je Tag und Quellgruppe
    rows = db.execute(select(func.date(Post.published_at), Post.source, is_x, func.count(Post.id))
                      .where(visible, Post.published_at >= since)
                      .group_by(func.date(Post.published_at), Post.source, is_x)).all()
    per_day = defaultdict(Counter)
    for d, source, x, n in rows:
        per_day[_as_day(d)][source_group(source, bool(x))] += n
    start = since.date()
    day_list = [start + timedelta(days=i) for i in range((now.date() - start).days + 1)]
    series = {g: [per_day[d][g] for d in day_list] for g in GROUPS}
    series = {g: v for g, v in series.items() if any(v)}
    by_group_30 = Counter()
    for d, c in per_day.items():
        if d >= since30.date():
            by_group_30.update(c)

    # Wochentage / Uhrzeit wuerde Einzelpersonen-Muster zeigen -> bewusst nicht

    # Bundeslaender (30 Tage)
    bl = db.execute(select(Post.bundesland, func.count(Post.id))
                    .where(visible, Post.published_at >= since30, Post.bundesland.is_not(None))
                    .group_by(Post.bundesland)).all()
    regionen = sorted(((BUNDESLAND_NAME.get(k, k), n) for k, n in bl if k), key=lambda r: -r[1])

    # Stichwoerter (30 Tage)
    kw = Counter()
    for (mk,) in db.execute(select(Post.matched_keywords)
                            .where(visible, Post.published_at >= since30, Post.matched_keywords.is_not(None))
                            .limit(50000)):
        kw.update(k.strip().lower() for k in (mk or "").split(",") if k.strip())

    # Koordination je Woche
    coord = _safe(db, lambda: db.execute(
        select(CoordinationCluster.first_seen_at, CoordinationCluster.is_alert)
        .where(CoordinationCluster.first_seen_at >= since)).all(), [])
    weeks = defaultdict(lambda: [0, 0])
    for seen, alert in coord:
        d = _as_day(seen)
        wk = d - timedelta(days=d.weekday())
        weeks[wk][0] += 1
        weeks[wk][1] += 1 if alert else 0
    week_list = sorted(weeks)

    # Parlamente, Kommunen, Werbung, Faktenchecks
    parl_rows = db.execute(select(func.date(Post.published_at), Post.source, func.count(Post.id))
                           .where(visible, Post.published_at >= since,
                                  Post.source.in_(("bundestag", "bundestag_dip")) | Post.source.like("landtag%"))
                           .group_by(func.date(Post.published_at), Post.source)).all()
    parl = Counter()
    for _d, source, n in parl_rows:
        parl["Bundestag" if source.startswith("bundestag") else "Landtage"] += n
    polls = _safe(db, lambda: db.scalar(select(func.count(AwPoll.id))), 0)
    council = _safe(db, lambda: db.scalar(select(func.count(CouncilPaper.id))
                                          .where(CouncilPaper.first_seen >= since)), 0)
    council_bodies = _safe(db, lambda: db.scalar(select(func.count(func.distinct(CouncilPaper.body_name)))), 0)
    ads = _safe(db, lambda: db.scalar(select(func.count(MetaAd.id)).where(MetaAd.start_at >= since)), 0)
    fc_total = _safe(db, lambda: db.execute(text("SELECT count(*) FROM faktenchecks")).scalar(), None)
    fc_recent = _safe(db, lambda: db.execute(
        text("SELECT count(*) FROM faktenchecks WHERE published_at >= :s"), {"s": since}).scalar(), None)
    fc_posts = _safe(db, lambda: db.execute(
        text("SELECT count(DISTINCT post_id) FROM post_faktenchecks")).scalar(), None)
    fc_sources = _safe(db, lambda: db.execute(
        text("SELECT quelle, count(*) FROM faktenchecks WHERE published_at >= :s GROUP BY quelle ORDER BY 2 DESC"),
        {"s": since}).all(), []) or []

    return {
        "days": days, "generated_at": now,
        "overview": {"total": total, "first": first, "last30": last30, "umfeld30": umfeld30, "channels": channels},
        "timeline": {"labels": [d.isoformat() for d in day_list], "series": series},
        "groups30": by_group_30.most_common(),
        "regionen": regionen,
        "keywords": kw.most_common(20),
        "coordination": {"labels": [w.isoformat() for w in week_list],
                         "clusters": [weeks[w][0] for w in week_list], "alerts": [weeks[w][1] for w in week_list]},
        "parlament": {"bundestag": parl["Bundestag"], "landtage": parl["Landtage"], "abstimmungen": polls,
                      "kommunal": council, "kommunen": council_bodies, "anzeigen": ads},
        "faktenchecks": {"total": fc_total, "recent": fc_recent, "posts": fc_posts,
                         "quellen": [(q, n) for q, n in fc_sources]},
    }


# ── Betrieb (nur Admin) ──────────────────────────────────────────────────────

ADMIN_TABLES = ("posts", "linked_resources", "post_reactions", "post_reaction_snapshots", "daily_summaries",
                "coordination_clusters", "monitored_channels", "candidate_sources", "faktenchecks",
                "post_faktenchecks", "aw_polls", "aw_votes", "council_papers", "meta_ads", "blog_posts",
                "pageview_daily")


def admin_stats(db: Session) -> dict:
    from app.models import BlogPost, CandidateSource, LinkedResource, Post, PostReaction

    now = datetime.now(timezone.utc)
    tables = []
    for t in ADMIN_TABLES:           # feste Liste, kein Nutzer-Input im SQL
        n = _safe(db, lambda t=t: db.execute(text(f"SELECT count(*) FROM {t}")).scalar(), None)
        tables.append((t, n))
    db_size = _safe(db, lambda: db.execute(text("SELECT pg_size_pretty(pg_database_size(current_database()))")).scalar())

    # Eingang der letzten 48 Stunden je Quelle (nach Erfassungszeit)
    rows = db.execute(select(Post.source, func.count(Post.id))
                      .where(Post.collected_at >= now - timedelta(hours=48)).group_by(Post.source)).all()
    week = db.execute(select(Post.source, func.count(Post.id))
                      .where(Post.collected_at >= now - timedelta(days=7)).group_by(Post.source)).all()
    inflow = {s: [n, 0] for s, n in rows}
    for s, n in week:
        inflow.setdefault(s, [0, 0])[1] = n

    backlog = {
        "triage_offen": db.scalar(select(func.count(Post.id)).where(Post.is_filtered_out.is_(False),
                                                                     Post.agent_reviewed_at.is_(None))) or 0,
        "triage_aelteste": db.scalar(select(func.min(Post.published_at)).where(
            Post.is_filtered_out.is_(False), Post.agent_reviewed_at.is_(None))),
        "x_ohne_reaktionen_7d": db.scalar(
            select(func.count(Post.id)).where(Post.url.contains("/status/"),
                                              Post.published_at >= now - timedelta(days=7),
                                              ~Post.id.in_(select(PostReaction.post_id)))) or 0,
        "links_fehler_7d": _safe(db, lambda: db.scalar(select(func.count(LinkedResource.id)).where(
            LinkedResource.status == "error", LinkedResource.fetched_at >= now - timedelta(days=7))), 0),
        "kandidaten_offen": _safe(db, lambda: db.scalar(select(func.count(CandidateSource.id)).where(
            CandidateSource.status == "pending")), None),
        "blog_entwuerfe": _safe(db, lambda: db.scalar(select(func.count(BlogPost.id)).where(
            BlogPost.status == "draft")), 0),
        "gefiltert_7d": db.scalar(select(func.count(Post.id)).where(
            Post.is_filtered_out.is_(True), Post.collected_at >= now - timedelta(days=7))) or 0,
    }

    # Wachstum: neue Posts je Kalenderwoche (12 Wochen)
    grow = db.execute(select(func.date(Post.collected_at), func.count(Post.id))
                      .where(Post.collected_at >= now - timedelta(weeks=12))
                      .group_by(func.date(Post.collected_at))).all()
    weeks = Counter()
    for d, n in grow:
        d = _as_day(d)
        weeks[d - timedelta(days=d.weekday())] += n
    return {"generated_at": now, "tables": tables, "db_size": db_size,
            "inflow": sorted(inflow.items(), key=lambda kv: -kv[1][1]), "backlog": backlog,
            "growth": sorted(weeks.items())}


# ── Je Account (nur Admin) ───────────────────────────────────────────────────

ACCOUNT_SORTS = {"gefunden", "7d", "vorgeprueft", "offen", "eskaliert", "recherchiert", "reaktionen", "gefiltert", "zuletzt"}


def account_stats(db: Session, q: str = "", source: str = "", sort: str = "gefunden", limit: int = 300) -> dict:
    """Je Kanal/Account: wie viele Beitraege gefunden und wie weit sie ausgewertet wurden.

    Begriffe (siehe app/agent/triage.py):
      gefunden      alle gesammelten Beitraege (auch gefilterte)
      gefiltert     vom Relevanzfilter aussortiert (nicht oeffentlich)
      vorgeprueft   vom Modell vorgeprueft (Triage-Notiz vorhanden)
      ohne Pruefung abgehakt, weil zu alt (Rueckstand) oder Parlaments-/Presse-Quelle
      offen         noch nicht vorgeprueft
      eskaliert     wartet auf den Recherche-Agenten
      recherchiert  vom Recherche-Agenten untersucht
      reaktionen    Reaktionszahlen (Likes, Reposts, Antworten) gemessen
    """
    from app.agent.triage import AWAITING_AGENT, SKIPPED_OLD, SKIPPED_SOURCE
    from app.models import Post, PostReaction

    since7 = datetime.now(timezone.utc) - timedelta(days=7)
    visible = Post.is_filtered_out.is_(False)
    reviewed = Post.agent_reviewed_at.is_not(None)
    skipped = Post.agent_note.in_((SKIPPED_OLD, SKIPPED_SOURCE))

    def n(cond):
        return func.sum(case((cond, 1), else_=0))

    cols = {
        "gefunden": func.count(Post.id),
        "7d": n(Post.published_at >= since7),
        "gefiltert": n(Post.is_filtered_out.is_(True)),
        "vorgeprueft": n(visible & reviewed & ~skipped & ((Post.agent_steps_taken == 0) | Post.agent_steps_taken.is_(None))),
        "ohne_pruefung": n(visible & reviewed & skipped),
        "offen": n(visible & Post.agent_reviewed_at.is_(None)
                   & (Post.agent_steps_taken.is_(None) | (Post.agent_steps_taken != AWAITING_AGENT))),
        "eskaliert": n(visible & Post.agent_reviewed_at.is_(None) & (Post.agent_steps_taken == AWAITING_AGENT)),
        "recherchiert": n(visible & reviewed & (Post.agent_steps_taken > 0)),
        "relevant": n(Post.agent_relevant.is_(True)),
        "reaktionen": func.count(PostReaction.id),
        "zuletzt": func.max(Post.published_at),
    }
    stmt = (select(Post.channel_or_account, Post.source, *[c.label(k) for k, c in cols.items()])
            .outerjoin(PostReaction, PostReaction.post_id == Post.id)
            .group_by(Post.channel_or_account, Post.source))
    if q:
        stmt = stmt.where(Post.channel_or_account.ilike(f"%{q}%"))
    if source:
        stmt = stmt.where(Post.source == source)
    key = sort if sort in ACCOUNT_SORTS else "gefunden"
    stmt = stmt.order_by(cols[key].desc(), Post.channel_or_account)

    rows = [dict(r._mapping) for r in db.execute(stmt.limit(limit))]
    for r in rows:
        for k in cols:
            if k != "zuletzt":
                r[k] = int(r[k] or 0)
        r["zuletzt"] = _as_dt(r["zuletzt"])
        base = r["gefunden"] - r["gefiltert"]
        r["quote"] = round(100 * (r["vorgeprueft"] + r["recherchiert"]) / base) if base else None
    totals = {k: sum(r[k] for r in rows) for k in cols if k != "zuletzt"}
    sources = [s for (s,) in db.execute(select(Post.source).distinct().order_by(Post.source))]
    total_accounts = db.scalar(select(func.count()).select_from(
        select(Post.channel_or_account, Post.source).group_by(Post.channel_or_account, Post.source).subquery())) or 0
    return {"rows": rows, "totals": totals, "sources": sources, "q": q, "source": source, "sort": key,
            "shown": len(rows), "total_accounts": total_accounts, "limit": limit}


def _as_dt(v):
    if v is None or isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v)[:19])
    except ValueError:
        return None

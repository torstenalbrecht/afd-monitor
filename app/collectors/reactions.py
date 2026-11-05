"""Reaktionskennzahlen aus Nitter + LLM-Stimmungsmessung.

Erweiterungen:
1. Mehrfach-Erfassung: Snapshots nach 1h, 6h, 24h, 7d
2. Viral-Alert: automatische Markierung bei Schwellenwerten
3. Export-Funktionen: JSON und CSV fuer journalistische Dokumentation
"""
import csv
import io
import json
import logging
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlparse

import httpx
from lxml import html as lxml_html
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.llm_batch import submit_and_wait
from app.models import Post, PostReaction

logger = logging.getLogger(__name__)

USER_AGENT = "afd-monitor-reactions/0.1"
REQUEST_TIMEOUT = 15

# Snapshot-Zeitpunkte in Stunden nach Veroeffentlichung
# Jede Statusseite kostet bei X eine "ConversationTimeline"-Abfrage, und dafuer sind die Limits je Konto knapp.
# Deshalb sparsam und per .env einstellbar:
#   REACTIONS_LIMIT=30          neue Posts je Lauf (Ersterfassung)
#   SNAPSHOT_LIMIT=40           Folgemessungen je Lauf
#   SNAPSHOT_HOURS=6,24         Zeitpunkte der Folgemessungen in Stunden nach Veroeffentlichung (frueher 1,6,24,168)
def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


def _env_hours(default: str = "6,24") -> list:
    try:
        hours = sorted({int(h) for h in os.environ.get("SNAPSHOT_HOURS", default).split(",") if h.strip()})
        return [h for h in hours if h > 0] or [6, 24]
    except ValueError:
        return [6, 24]


SNAPSHOT_HOURS = _env_hours()
REACTIONS_LIMIT = _env_int("REACTIONS_LIMIT", 30)
SNAPSHOT_LIMIT = _env_int("SNAPSHOT_LIMIT", 40)

# Viral-Alert-Schwellenwerte (konfigurierbar)
VIRAL_THRESHOLDS = {
    "reply_count": 500,       # Viele Replies = mogliche Kritikwelle
    "like_count": 1000,       # Viele Likes = breite Zustimmung
    "retweet_count": 500,     # Viele RTs = Verbreitung
    "ratio": 2.0,             # replies/likes > 2.0 = Ratio (Kritikwelle)
}

SENTIMENT_SYSTEM = """\
Du bewertest die Reaktionen auf einen Tweet/Post anhand der Engagement-Kennzahlen
und des Post-Textes. Antworte NUR als JSON (kein Markdown):
{"sentiment": "positiv|negativ|neutral|gemischt", "note": "1-2 Saetze sachliche Begruendung"}

Kriterien:
- positiv: hohe Like/RT-Zahlen bei kontroversem Inhalt = Zustimmung in der Basis
- negativ: sehr viele Replies im Verhaeltnis zu Likes = Ratio (Kritikwelle)
- gemischt: ausgeglichenes Bild
- neutral: keine auffaelligen Kennzahlen oder reiner Informationspost
"""


# ──────────────────────────────────────────────────────────────────────────────
# Nitter-Scraping
# ──────────────────────────────────────────────────────────────────────────────

REQUEST_GAP = 3.0            # Sekunden Mindestabstand zwischen zwei Nitter-Abrufen (plus 0..1 s Zufall)
_last_request = [0.0]
_blocked_until = [0.0]       # nach HTTP 429 bis dahin keine Abrufe mehr
_fail_streak = [0]           # Fehler in Folge; ab FAIL_LIMIT wird der Rest des Laufs ausgelassen
FAIL_LIMIT = 8


def _pace() -> None:
    wait = _last_request[0] + REQUEST_GAP + random.random() - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_request[0] = time.monotonic()


def rate_limited() -> bool:
    """True, solange die Instanz nach einem 429 geschont wird. Schleifen sollten dann abbrechen."""
    return time.monotonic() < _blocked_until[0]


def note_rate_limit(retry_after: Optional[str]) -> None:
    try:
        secs = int(retry_after) if retry_after else 60
    except ValueError:
        secs = 60
    secs = max(30, min(secs, 900))
    _blocked_until[0] = time.monotonic() + secs
    logger.warning("Nitter antwortet 429 (zu viele Anfragen). Pause fuer %d s, der Lauf wird abgebrochen.", secs)


def fetch_status_html(post_url: str, nitter_base: str) -> Optional[str]:
    """Rohes HTML der Nitter-Statusseite (None bei Fehler oder Drosselung)."""
    if not _extract_tweet_id(post_url) or rate_limited():
        return None
    nitter_url = f"{nitter_base.rstrip('/')}{urlparse(post_url).path}"
    _pace()
    try:
        with httpx.Client(headers={"User-Agent": USER_AGENT},
                          timeout=REQUEST_TIMEOUT, follow_redirects=True) as client:
            resp = client.get(nitter_url)
            if resp.status_code == 429:
                note_rate_limit(resp.headers.get("retry-after"))
                return None
            resp.raise_for_status()
            _fail_streak[0] = 0
            return resp.text
    except Exception as exc:
        code = getattr(getattr(exc, "response", None), "status_code", None)
        _fail_streak[0] += 1
        if _fail_streak[0] <= 3:
            logger.warning("Nitter-Abruf fehlgeschlagen (%s): %s%s -- %s", urlparse(nitter_url).hostname,
                           type(exc).__name__, f" {code}" if code else "", urlparse(nitter_url).path)
        if _fail_streak[0] >= FAIL_LIMIT:
            _blocked_until[0] = time.monotonic() + 900
            logger.warning("Nitter: %d Statusseiten in Folge nicht abrufbar (zuletzt %s) -- Reaktionen fuer diesen "
                           "Lauf ausgelassen. Pruefen: curl -s -o /dev/null -w '%%{http_code}' http://nitter:8080%s",
                           _fail_streak[0], code or type(exc).__name__, urlparse(nitter_url).path)
            _fail_streak[0] = 0
        return None


def fetch_nitter_stats(post_url: str, nitter_base: str) -> Optional[dict]:
    html = fetch_status_html(post_url, nitter_base)
    return None if html is None else _parse_nitter_stats(html)


def _extract_tweet_id(url: str) -> Optional[str]:
    m = re.search(r"/status/(\d+)", url or "")
    return m.group(1) if m else None


_STAT_ICONS = {"icon-comment": "reply_count", "icon-retweet": "retweet_count",
               "icon-quote": "quote_count", "icon-heart": "like_count"}


def _parse_stats_dom(html: str) -> dict:
    """Nitter: <span class="tweet-stat"><div class="icon-container"><span class="icon-heart"></span> 1,234</div></span>.
    Die Zahl steht als Text hinter dem Icon; bei 0 fehlt sie ganz."""
    try:
        doc = lxml_html.fromstring(html)
    except Exception:
        return {}
    blocks = (doc.xpath("//*[contains(concat(' ', normalize-space(@class), ' '), ' main-tweet ')]"
                        "//*[contains(concat(' ', normalize-space(@class), ' '), ' tweet-stats ')]")
              or doc.xpath("(//*[contains(concat(' ', normalize-space(@class), ' '), ' tweet-stats ')])[1]"))
    if not blocks:
        return {}
    stats = {}
    for stat in blocks[0].xpath(".//*[contains(concat(' ', normalize-space(@class), ' '), ' tweet-stat ')]"):
        for icon in stat.xpath(".//*[starts-with(@class, 'icon-')]"):
            key = _STAT_ICONS.get((icon.get("class") or "").split()[0])
            if key:
                m = re.search(r"[0-9][0-9.,]*\s*[KMkm]?", stat.text_content() or "")
                stats[key] = (_parse_count(m.group(0).replace(" ", "")) if m else 0) or 0
    return stats


def _parse_nitter_stats(html: str) -> dict:
    stats = _parse_stats_dom(html)
    if stats:
        return stats
    patterns = {
        "reply_count":   r'class="icon-comment[^"]*"[^>]*>[^<]*</span>\s*<span[^>]*>([0-9,\.KMk]+)',
        "retweet_count": r'class="icon-retweet[^"]*"[^>]*>[^<]*</span>\s*<span[^>]*>([0-9,\.KMk]+)',
        "quote_count":   r'class="icon-quote[^"]*"[^>]*>[^<]*</span>\s*<span[^>]*>([0-9,\.KMk]+)',
        "like_count":    r'class="icon-heart[^"]*"[^>]*>[^<]*</span>\s*<span[^>]*>([0-9,\.KMk]+)',
    }
    for key, pattern in patterns.items():
        m = re.search(pattern, html)
        if m:
            stats[key] = _parse_count(m.group(1))
    return stats


def stats_snippet(html: str, width: int = 700) -> str:
    """Zur Fehlersuche: der tweet-stats-Block (oder der Seitentitel), ohne Konten/Texte der Antworten."""
    i = html.find("tweet-stats")
    if i >= 0:
        return re.sub(r"\s+", " ", html[max(0, i - 40): i + width])
    t = re.search(r"<title>(.*?)</title>", html, re.S | re.I)
    return f"kein tweet-stats-Block; Titel: {re.sub(chr(10), ' ', (t.group(1) if t else '?')[:100])}"


def _parse_count(value: str) -> Optional[int]:
    value = value.strip().replace(",", "")
    try:
        if value.upper().endswith("K"):
            return int(float(value[:-1]) * 1_000)
        if value.upper().endswith("M"):
            return int(float(value[:-1]) * 1_000_000)
        return int(float(value))
    except ValueError:
        return None


# ──────────────────────────────────────────────────────────────────────────────
# 1. Mehrfach-Erfassung: Snapshots
# ──────────────────────────────────────────────────────────────────────────────

def _get_nitter_instances():
    return get_settings().nitter_instance_list


_INSTANCE_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(:\d+)?/?$")


def safe_preview(url: str) -> str:
    """Nur der Host-aehnliche Anfang einer Adresse (nie ein moeglicher Geheimwert dahinter)."""
    m = re.match(r"^(https?://)?[A-Za-z0-9.-]*", (url or "").strip())
    return (m.group(0) if m else "") + "..."


def valid_instance(url: str) -> bool:
    """Nitter-Adresse ohne Pfad/Sonderzeichen (faengt z. B. eine verklebte .env-Zeile ab)."""
    return bool(_INSTANCE_RE.match((url or "").strip()))


def x_url_condition():
    """SQL-Bedingung: Post-Adresse gehoert zu Twitter/X oder zu einer konfigurierten Nitter-Instanz."""
    from sqlalchemy import or_
    conds = [Post.url.contains("twitter.com"), Post.url.contains("nitter."), Post.url.contains("://x.com/")]
    for inst in _get_nitter_instances():
        host = urlparse(inst).hostname if valid_instance(inst) else None
        if host:
            conds.append(Post.url.contains(f"://{host}/"))
    for host in get_settings().nitter_link_host_list:
        conds.append(Post.url.contains(f"://{host}/"))
    return or_(*conds)




def _fetch_stats_with_fallback(post_url: str, idx: int) -> Optional[dict]:
    instances = _get_nitter_instances()
    if not instances:
        return None
    nitter = instances[idx % len(instances)]
    stats = fetch_nitter_stats(post_url, nitter)
    if not stats and len(instances) > 1:
        nitter = instances[(idx + 1) % len(instances)]
        stats = fetch_nitter_stats(post_url, nitter)
    return stats


def process_snapshots(db: Session, limit: Optional[int] = None) -> int:
    """Erfasst Snapshots fuer Posts die einen Zeitpunkt erreicht haben."""
    limit = SNAPSHOT_LIMIT if limit is None else limit
    from app.models import PostReactionSnapshot

    # Posts die fuer mindestens einen Snapshot-Zeitpunkt faellig sind
    now = datetime.now(timezone.utc)
    candidates = _get_snapshot_candidates(db, now, limit)
    if not candidates:
        logger.info("Snapshots: keine faelligen Posts.")
        return 0

    saved = 0
    for idx, (post, hours_due) in enumerate(candidates):
        if rate_limited():
            break
        stats = _fetch_stats_with_fallback(post.url, idx)
        if not stats:
            continue
        hours_since = int((now - post.published_at).total_seconds() / 3600)
        db.add(PostReactionSnapshot(
            post_id=post.id,
            snapshot_at=now,
            hours_after_publish=hours_since,
            retweet_count=stats.get("retweet_count"),
            like_count=stats.get("like_count"),
            reply_count=stats.get("reply_count"),
            quote_count=stats.get("quote_count"),
        ))

        # Aktuellsten Stand in post_reactions aktualisieren
        reaction = db.scalars(
            select(PostReaction).where(PostReaction.post_id == post.id)
        ).first()
        if reaction:
            reaction.retweet_count = stats.get("retweet_count", reaction.retweet_count)
            reaction.like_count    = stats.get("like_count",    reaction.like_count)
            reaction.reply_count   = stats.get("reply_count",   reaction.reply_count)
            reaction.quote_count   = stats.get("quote_count",   reaction.quote_count)
        saved += 1

    db.commit()

    # Viral-Alerts pruefen
    check_viral_alerts(db)

    logger.info("Snapshots: %d Posts aktualisiert", saved)
    return saved


def _get_snapshot_candidates(db: Session, now: datetime, limit: int) -> list:
    """Gibt Posts zurueck die fuer mindestens einen Snapshot-Zeitpunkt faellig sind."""
    from app.models import PostReactionSnapshot

    # Nur Twitter/Nitter-Posts die maximal 8 Tage alt sind
    cutoff = now - timedelta(days=8)
    posts = list(db.scalars(
        select(Post)
        .where(Post.source.in_(["rss", "twitter"]))
        .where(Post.url.isnot(None))
        .where(x_url_condition())
        .where(Post.is_filtered_out.is_(False))
        .where(Post.published_at >= cutoff)
        .order_by(Post.published_at.desc())
        .limit(limit * 3)
    ))

    candidates = []
    for post in posts:
        hours_since = (now - post.published_at).total_seconds() / 3600
        existing_hours = set(
            r[0] for r in db.execute(
                select(PostReactionSnapshot.hours_after_publish)
                .where(PostReactionSnapshot.post_id == post.id)
            ).all() if r[0] is not None
        )
        # Welche Snapshot-Stunden sind noch nicht erfasst und bereits faellig?
        due = [h for h in SNAPSHOT_HOURS if h <= hours_since and h not in existing_hours]
        if due:
            candidates.append((post, due[0]))
        if len(candidates) >= limit:
            break

    return candidates


# ──────────────────────────────────────────────────────────────────────────────
# 2. Viral-Alert
# ──────────────────────────────────────────────────────────────────────────────

def check_viral_alerts(db: Session) -> int:
    """Markiert Posts die Viral-Schwellenwerte ueberschreiten."""
    reactions = list(db.scalars(
        select(PostReaction)
        .where(PostReaction.is_viral_alert.is_(False))
        .where(PostReaction.like_count.isnot(None))
    ))

    alerted = 0
    hits = []
    for reaction in reactions:
        reasons = _check_thresholds(reaction)
        if reasons:
            reaction.is_viral_alert = True
            reaction.alert_reason = " | ".join(reasons)
            alerted += 1
            post = db.get(Post, reaction.post_id)
            hits.append((post, reaction.alert_reason))
            logger.warning(
                "VIRAL ALERT: %s (%s) — %s",
                post.channel_or_account if post else "?",
                post.url if post else "?",
                reaction.alert_reason,
            )

    if alerted:
        db.commit()
        logger.info("Viral-Alerts: %d neue Markierungen", alerted)
        _notify_viral(hits)
    return alerted


def _notify_viral(hits: list) -> None:
    """Eine Sammelnachricht je Lauf (ALERT_VIRAL=true), nicht eine pro Beitrag."""
    import os
    if os.environ.get("ALERT_VIRAL", "").lower() not in ("1", "true", "yes", "ja"):
        return
    lines = [f"{len(hits)} Beitrag/Beiträge gehen gerade viral:"]
    for post, reason in hits[:5]:
        lines.append(f"• {post.channel_or_account if post else '?'}: {reason}\n  {post.url if post and post.url else ''}".rstrip())
    if len(hits) > 5:
        lines.append(f"… und {len(hits) - 5} weitere: https://afd-monitor.de/admin/viral-alerts")
    try:
        from app import notify
        notify.send("AfD-Monitor: Viral-Alarm", "\n".join(lines))
    except Exception:
        logger.exception("Viral-Benachrichtigung fehlgeschlagen")


def _check_thresholds(reaction: PostReaction) -> list:
    reasons = []
    likes   = reaction.like_count   or 0
    replies = reaction.reply_count  or 0
    rts     = reaction.retweet_count or 0

    if replies >= VIRAL_THRESHOLDS["reply_count"]:
        reasons.append(f"{replies} Replies (Schwelle: {VIRAL_THRESHOLDS['reply_count']})")
    if likes >= VIRAL_THRESHOLDS["like_count"]:
        reasons.append(f"{likes} Likes (Schwelle: {VIRAL_THRESHOLDS['like_count']})")
    if rts >= VIRAL_THRESHOLDS["retweet_count"]:
        reasons.append(f"{rts} Retweets (Schwelle: {VIRAL_THRESHOLDS['retweet_count']})")
    if likes > 0 and replies / likes >= VIRAL_THRESHOLDS["ratio"]:
        ratio = replies / likes
        reasons.append(f"Ratio {ratio:.1f} (Replies/Likes, Schwelle: {VIRAL_THRESHOLDS['ratio']})")
    return reasons


def get_viral_posts(db: Session, limit: int = 50) -> list:
    """Gibt Posts mit aktivem Viral-Alert zurueck."""
    return list(db.execute(
        select(Post, PostReaction)
        .join(PostReaction, PostReaction.post_id == Post.id)
        .where(PostReaction.is_viral_alert.is_(True))
        .order_by(PostReaction.like_count.desc().nulls_last())
        .limit(limit)
    ).all())


# ──────────────────────────────────────────────────────────────────────────────
# 3. Export-Funktionen
# ──────────────────────────────────────────────────────────────────────────────

def export_post_json(db: Session, post_id: str) -> Optional[dict]:
    """Vollstaendige Dokumentation eines Posts inkl. Reaktions-Zeitreihe."""
    from app.models import PostReactionSnapshot

    post = db.get(Post, post_id)
    if not post:
        return None

    reaction = db.scalars(
        select(PostReaction).where(PostReaction.post_id == post.id)
    ).first()

    snapshots = list(db.execute(
        select(PostReactionSnapshot)
        .where(PostReactionSnapshot.post_id == post.id)
        .order_by(PostReactionSnapshot.snapshot_at.asc())
    ).scalars())

    return {
        "post": {
            "id": str(post.id),
            "source": post.source,
            "channel": post.channel_or_account,
            "bundesland": post.bundesland,
            "url": post.url,
            "published_at": post.published_at.isoformat(),
            "collected_at": post.collected_at.isoformat(),
            "text": post.text,
            "matched_keywords": post.matched_keywords,
        },
        "reactions": {
            "retweet_count":  reaction.retweet_count  if reaction else None,
            "like_count":     reaction.like_count      if reaction else None,
            "reply_count":    reaction.reply_count     if reaction else None,
            "quote_count":    reaction.quote_count     if reaction else None,
            "sentiment":      reaction.sentiment       if reaction else None,
            "sentiment_note": reaction.sentiment_note  if reaction else None,
            "is_viral_alert": reaction.is_viral_alert  if reaction else False,
            "alert_reason":   reaction.alert_reason    if reaction else None,
        } if reaction else None,
        "snapshots": [
            {
                "snapshot_at": s.snapshot_at.isoformat(),
                "hours_after_publish": s.hours_after_publish,
                "retweet_count": s.retweet_count,
                "like_count": s.like_count,
                "reply_count": s.reply_count,
                "quote_count": s.quote_count,
            }
            for s in snapshots
        ],
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "note": "Exportiert von AfD-Monitor. Keine Einzelkommentare gespeichert -- nur aggregierte Kennzahlen.",
    }


def export_summary_csv(db: Session, summary_date, bundesland=None) -> Optional[str]:
    """CSV-Export aller Posts einer Tageszusammenfassung mit Reaktionsdaten."""
    from app.models import DailySummary, SummaryItem

    summary = db.scalars(
        select(DailySummary).where(
            DailySummary.summary_date == summary_date,
            DailySummary.bundesland == bundesland,
        )
    ).first()
    if not summary:
        return None

    posts = list(db.scalars(
        select(Post)
        .join(SummaryItem, SummaryItem.post_id == Post.id)
        .where(SummaryItem.summary_id == summary.id)
        .order_by(Post.published_at.asc())
    ))

    reactions = {
        r.post_id: r for r in db.scalars(
            select(PostReaction)
            .where(PostReaction.post_id.in_([p.id for p in posts]))
        )
    }

    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow([
        "Datum", "Uhrzeit", "Quelle", "Kanal", "Bundesland",
        "URL", "Text", "Keywords",
        "Retweets", "Likes", "Replies", "Quotes",
        "Sentiment", "Sentiment-Notiz", "Viral-Alert", "Alert-Grund",
    ])

    for post in posts:
        r = reactions.get(post.id)
        writer.writerow([
            post.published_at.strftime("%Y-%m-%d"),
            post.published_at.strftime("%H:%M:%S"),
            post.source,
            post.channel_or_account,
            post.bundesland or "",
            post.url or "",
            post.text.replace("\n", " "),
            post.matched_keywords or "",
            r.retweet_count if r else "",
            r.like_count    if r else "",
            r.reply_count   if r else "",
            r.quote_count   if r else "",
            r.sentiment      if r else "",
            r.sentiment_note if r else "",
            "JA" if (r and r.is_viral_alert) else "NEIN",
            r.alert_reason   if (r and r.alert_reason) else "",
        ])

    return output.getvalue()


# ──────────────────────────────────────────────────────────────────────────────
# Urspruengliche Ersterfassung (unveraendert, fuer neue Posts)
# ──────────────────────────────────────────────────────────────────────────────

def process_pending_reactions(db: Session, limit: Optional[int] = None) -> int:
    """Ersterfassung fuer neue Posts ohne Reaktionsdaten."""
    limit = REACTIONS_LIMIT if limit is None else limit
    from sqlalchemy import or_
    instances = _get_nitter_instances()
    if not instances:
        logger.info("NITTER_BASE_URL nicht konfiguriert, ueberspringe Reactions.")
        return 0

    already_stmt = select(PostReaction.post_id)
    stmt = (
        select(Post)
        .where(Post.source.in_(["rss", "twitter"]))
        .where(Post.url.isnot(None))
        .where(x_url_condition())
        .where(Post.is_filtered_out.is_(False))
        .where(Post.id.not_in(already_stmt))
        .order_by(Post.published_at.desc())
        .limit(limit)
    )
    posts = list(db.scalars(stmt))
    if not posts:
        logger.info("Reactions: keine neuen Twitter-Posts.")
        return 0

    fetched = []
    for idx, post in enumerate(posts):
        if rate_limited():
            break
        stats = _fetch_stats_with_fallback(post.url, idx)
        if stats:
            fetched.append({"post": post, "stats": stats})
    if not fetched:
        logger.warning("Reactions: bei %d Posts keine Zahlen von Nitter gelesen, nichts gespeichert.", len(posts))
        return 0

    batch_requests = [
        {
            "custom_id": f"reaction-{i}",
            "model_key": "triage",
            "max_tokens": 150,
            "system": SENTIMENT_SYSTEM,
            "messages": [{"role": "user", "content": (
                f"Post-Text: {item['post'].text[:500]}\n"
                f"Retweets: {item['stats'].get('retweet_count', 'unbekannt')} | "
                f"Likes: {item['stats'].get('like_count', 'unbekannt')} | "
                f"Replies: {item['stats'].get('reply_count', 'unbekannt')} | "
                f"Quotes: {item['stats'].get('quote_count', 'unbekannt')}"
            )}],
        }
        for i, item in enumerate(fetched)
    ]
    results = submit_and_wait(batch_requests)

    saved = 0
    for i, item in enumerate(fetched):
        post  = item["post"]
        stats = item["stats"]
        raw   = results.get(f"reaction-{i}")
        sentiment = sentiment_note = None
        if raw:
            try:
                cleaned = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
                parsed = json.loads(cleaned)
                sentiment      = parsed.get("sentiment")
                sentiment_note = parsed.get("note")
            except Exception:
                pass

        db.add(PostReaction(
            post_id=post.id,
            retweet_count=stats.get("retweet_count"),
            like_count=stats.get("like_count"),
            reply_count=stats.get("reply_count"),
            quote_count=stats.get("quote_count"),
            sentiment=sentiment,
            sentiment_note=sentiment_note,
        ))
        saved += 1

    db.commit()
    check_viral_alerts(db)
    logger.info("Reactions: %d Posts ersterfasst", saved)
    return saved


# ──────────────────────────────────────────────────────────────────────────────
# Manueller Start / Diagnose
# ──────────────────────────────────────────────────────────────────────────────

def diagnose(db: Session) -> list:
    """Zeigt, warum die Reaktions-Messung (nicht) arbeitet. Gibt Textzeilen zurueck."""
    from sqlalchemy import func, or_
    from app.models import PostReactionSnapshot
    out = []
    instances = _get_nitter_instances()
    good = [i for i in instances if valid_instance(i)]
    out.append(f"NITTER_BASE_URL: {', '.join(good) if good else 'KEINE GUELTIGE ADRESSE -> der Job tut nichts' if instances else 'NICHT GESETZT -> der Job tut nichts'}")
    for inst in instances:
        if not valid_instance(inst):
            out.append(f"  UNGUELTIGE Adresse in NITTER_BASE_URL: {safe_preview(inst)} (Zeilenumbruch in der .env vergessen? Nur http(s)://host erlaubt)")
    twitter_cond = x_url_condition()
    n_tw = db.scalar(select(func.count()).select_from(Post).where(Post.url.isnot(None)).where(twitter_cond)) or 0
    n_rx = db.scalar(select(func.count()).select_from(PostReaction)) or 0
    n_sn = db.scalar(select(func.count()).select_from(PostReactionSnapshot)) or 0
    out.append(f"Posts mit Twitter/X-Adresse: {n_tw}")
    out.append(f"Zeilen post_reactions: {n_rx} | post_reaction_snapshots: {n_sn}")
    if n_tw == 0:
        out.append("-> Es gibt keine Twitter/X-Posts. Ohne sie gibt es nichts zu messen (RSS/Nitter-Quelle fuer X-Konten einrichten).")
    if instances:
        newest = db.scalars(select(Post).where(Post.url.isnot(None)).where(twitter_cond)
                            .order_by(Post.published_at.desc()).limit(1)).first()
        if newest:
            stats = _fetch_stats_with_fallback(newest.url, 0)
            out.append(f"Testabruf {newest.url}: {stats if stats else 'KEINE ZAHLEN (Instanz nicht erreichbar oder Seite ohne Zaehler)'}")
            if not stats:
                html = fetch_status_html(newest.url, instances[0])
                out.append("  HTML-Ausschnitt: " + (stats_snippet(html) if html else "Seite nicht abrufbar"))
    return out


if __name__ == "__main__":
    import argparse
    from app.db import SessionLocal
    ap = argparse.ArgumentParser(description="Reaktions-Messung von Hand starten")
    ap.add_argument("--status", action="store_true", help="nur diagnostizieren (Konfiguration, Zeilenzahlen, ein Testabruf)")
    ap.add_argument("--limit", type=int, default=None, help="Posts je Lauf (Standard: REACTIONS_LIMIT bzw. SNAPSHOT_LIMIT)")
    ap.add_argument("--snapshots", action="store_true", help="zusaetzlich Snapshots (1h/6h/24h/7d) erfassen")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with SessionLocal() as db:
        if a.status:
            print("\n".join(diagnose(db)))
        else:
            print(f"Ersterfassung: {process_pending_reactions(db, limit=a.limit)} Posts")
            if a.snapshots:
                print(f"Snapshots: {process_snapshots(db, limit=a.limit)} Posts")

import logging
import os
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional

from app.textclean import html_to_text
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.llm_batch import submit_and_wait
from app.models import DailySummary, Post, SummaryItem

logger = logging.getLogger(__name__)

MAX_CHARS_PER_POST = 500
MAX_POSTS_IN_PROMPT = 80   # Reduziert von 150 -- verhindert zu lange Prompts
# Wie weit rueckwirkend verpasste Tage nachgeholt werden (je Tag eine eigene Presseschau).
# Aeltere, noch nicht zusammengefasste Beitraege werden bewusst ignoriert.
CATCHUP_DAYS = int(os.environ.get("SUMMARY_CATCHUP_DAYS", "14"))
FRESH_HOURS = 24           # Beitraege der letzten 24 h gehoeren zur Presseschau des Zieldatums

SYSTEM_PROMPT = """\
Du erstellst eine taeglich Presseschau aus oeffentlichen Social-Media- und \
News-Beitraegen rund um die AfD und ihr Umfeld fuer ein journalistisches \
Monitoring-Dashboard.

Regeln:
- Schreibe sachlich, analytisch und distanziert.
- Fasse Themen und Tendenzen zusammen, statt einzelne Posts woertlich zu zitieren.
- Gruppiere nach Themen (z.B. Migration, Wirtschaft, interne Parteiquerelen).
- Wenn Beitraege zu Gewalt aufrufen oder bedrohen, hebe das als eigenen \
  Abschnitt "Auffaelligkeiten" hervor -- rein deskriptiv.
- Nenne am Ende jedes Themenblocks Kanal/Quelle in Klammern.
- Kanaele mit dem Zusatz "[Umfeld-Medium]" sind Medien aus dem Umfeld der Partei, KEINE \
Parteikanaele: Stelle deren Aussagen nie als Position der AfD dar, sondern kennzeichne \
sie als Medium aus dem Umfeld.
- Schreibe die Zusammenfassung VOLLSTAENDIG zu Ende -- breche keinen Satz ab.
- Antworte auf Deutsch, in Markdown, ohne Praeambel.
"""


def generate_daily_summary(
    db: Session,
    target_date: Optional[date] = None,
    bundesland: Optional[str] = None,
) -> Optional[DailySummary]:
    results = generate_daily_summaries(db, target_date=target_date, bundeslaender=[bundesland])
    return results[0] if results else None


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def select_posts(posts: List[Post], limit: int = MAX_POSTS_IN_PROMPT) -> List[Post]:
    """Hoechstens `limit` Beitraege, reihum ueber die Kanaele und je Kanal die neuesten zuerst.
    So verdraengt weder ein einzelner Kanal (z.B. 20 Bundestags-Drucksachen) die Presse,
    noch fallen die aktuellsten Beitraege weg."""
    if len(posts) <= limit:
        return sorted(posts, key=lambda p: _utc(p.published_at))
    by_channel: dict = defaultdict(list)
    for p in sorted(posts, key=lambda p: _utc(p.published_at), reverse=True):
        by_channel[f"{p.source}:{p.channel_or_account}"].append(p)
    picked: List[Post] = []
    queues = list(by_channel.values())
    while len(picked) < limit and queues:
        for q in list(queues):
            if len(picked) >= limit:
                break
            picked.append(q.pop(0))
            if not q:
                queues.remove(q)
    return sorted(picked, key=lambda p: _utc(p.published_at))


def _bucket_posts(posts: List[Post], target_date: date, now: datetime) -> dict:
    """Ordnet Beitraege einem Presseschau-Datum zu: die letzten 24 h dem Zieldatum, aeltere ihrem
    eigenen Veroeffentlichungstag (Nachholen verpasster Tage)."""
    fresh_start = now - timedelta(hours=FRESH_HOURS)
    buckets: dict = defaultdict(list)
    for p in posts:
        pub = _utc(p.published_at)
        buckets[target_date if pub >= fresh_start else pub.date()].append(p)
    return buckets


def generate_daily_summaries(
    db: Session,
    target_date: Optional[date] = None,
    bundeslaender: Optional[List[Optional[str]]] = None,
) -> List[DailySummary]:
    now = datetime.now(timezone.utc)
    target_date = target_date or now.date()
    bundeslaender = bundeslaender if bundeslaender is not None else [None]

    scopes = []
    for land in bundeslaender:
        posts = _unsummarized_posts(db, land, since=now - timedelta(days=CATCHUP_DAYS))
        for day, day_posts in sorted(_bucket_posts(posts, target_date, now).items()):
            if day != target_date:
                # Verpasster Tag: nur nachholen, wenn es dafuer noch keine Presseschau gibt.
                exists = db.scalar(select(DailySummary.id).where(
                    DailySummary.summary_date == day,
                    DailySummary.bundesland.is_(None) if land is None else DailySummary.bundesland == land,
                ).limit(1))
                if exists:
                    continue
            chosen = select_posts(day_posts)
            scopes.append({"bundesland": land, "posts": chosen, "date": day,
                           "fresh": day == target_date})

    if not scopes:
        logger.info("Keine neuen Posts fuer Zusammenfassung.")
        return []

    batch_requests = [
        {
            "custom_id": f"summary-{i}",
            "model_key": "default",
            "max_tokens": 4000,   # Erhoehen von 2000 -- verhindert abgeschnittene Zusammenfassungen
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": _build_prompt(
                scope["posts"], None if scope["fresh"] else scope["date"])}],
        }
        for i, scope in enumerate(scopes)
    ]
    results = submit_and_wait(batch_requests)

    created = []
    for i, scope in enumerate(scopes):
        text = results.get(f"summary-{i}")
        if not text:
            logger.warning("Kein Ergebnis fuer %s (%s, %d Posts) -- Batch-Fehler?",
                           scope["date"], scope["bundesland"] or "Bund", len(scope["posts"]))
            continue
        summary = DailySummary(
            summary_date=scope["date"],
            bundesland=scope["bundesland"],
            post_count=len(scope["posts"]),
            summary_text=text,
        )
        db.add(summary)
        db.flush()
        for post in scope["posts"]:
            db.add(SummaryItem(summary_id=summary.id, post_id=post.id))
        logger.info(
            "Zusammenfassung erstellt: %s (%s), %d Posts",
            scope["date"], scope["bundesland"] or "Bund", len(scope["posts"])
        )
        created.append(summary)

    db.commit()
    return created


def _unsummarized_posts(db: Session, bundesland: Optional[str], since: Optional[datetime] = None) -> List[Post]:
    already = select(SummaryItem.post_id)
    stmt = (
        select(Post)
        .where(Post.is_filtered_out.is_(False))
        .where(Post.id.not_in(already))
    )
    if since is not None:
        stmt = stmt.where(Post.published_at >= since)
    if bundesland is not None:
        stmt = stmt.where(Post.bundesland == bundesland)
    return list(db.scalars(stmt.order_by(Post.published_at.asc())))


def _build_prompt(posts: List[Post], day: Optional[date] = None) -> str:
    by_channel: dict = defaultdict(list)
    for post in posts:
        by_channel[f"{post.source}:{post.channel_or_account}"].append(post)
    sections = []
    for channel, channel_posts in by_channel.items():
        tag = " [Umfeld-Medium]" if all(getattr(p, "category", None) == "umfeld" for p in channel_posts) else ""
        lines = [f"### {channel}{tag} ({len(channel_posts)} Beitraege)"]
        for p in channel_posts:
            lines.append(f"- [{p.published_at:%Y-%m-%d %H:%M}] {html_to_text(p.text)[:MAX_CHARS_PER_POST]}")
        sections.append("\n".join(lines))
    intro = (f"{len(posts)} Beitraege vom {day:%d.%m.%Y}. " if day
             else f"{len(posts)} Beitraege aus den letzten 24 Stunden. ")
    return intro + "Erstelle eine vollstaendige Zusammenfassung.\n\n" + "\n\n".join(sections)

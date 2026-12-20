import logging
import os
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional

from app.textclean import html_to_text
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.llm_batch import run_anthropic_direct, submit_and_wait
from app.models import DailySummary, Post, SummaryItem

logger = logging.getLogger(__name__)

# Wie viele Beitraege (bzw. Kampagnen-Texte) die KI im Wortlaut sieht. Alle anderen Beitraege des Tages
# gehen als Zahlen in den "Ueberblick" ein. Ueber SUMMARY_MAX_POSTS / SUMMARY_MAX_CHARS einstellbar;
# mit Ollama (CPU) gelten kleinere Werte, sonst dauert eine Presseschau zu lange.
MAX_POSTS_IN_PROMPT = int(os.environ.get("SUMMARY_MAX_POSTS", "300"))
MAX_CHARS_PER_POST = int(os.environ.get("SUMMARY_MAX_CHARS", "350"))
OLLAMA_MAX_POSTS, OLLAMA_MAX_CHARS = 60, 400
PRIORITY_SHARE = 0.6       # hoechstens dieser Anteil fuer relevante Beitraege + Kampagnen, Rest fuer die Breite
DUP_MIN_CHARS = 40         # kuerzere Texte ("Danke!") gelten nicht als Kampagne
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
- Der Abschnitt "Ueberblick" enthaelt Zahlen zu ALLEN Beitraegen des Zeitraums; darunter steht nur eine \
Auswahl im Wortlaut. Nutze den Ueberblick fuer die Gewichtung der Themen und nenne Zahlen nur aus ihm -- \
erfinde keine. Ein Zusatz "[wortgleich auf N Kanaelen]" bedeutet eine koordinierte Kampagne.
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


def limits() -> tuple:
    """(Beitraege, Zeichen je Beitrag) fuer den aktuellen Anbieter."""
    from app.llm_batch import _provider_for
    if _provider_for("default") == "ollama":
        return min(MAX_POSTS_IN_PROMPT, OLLAMA_MAX_POSTS), min(MAX_CHARS_PER_POST, OLLAMA_MAX_CHARS)
    return MAX_POSTS_IN_PROMPT, MAX_CHARS_PER_POST


def _dup_key(p: Post) -> Optional[str]:
    t = re.sub(r"\s+", " ", html_to_text(p.text or "")).strip().lower()
    return t[:280] if len(t) >= DUP_MIN_CHARS else None


def group_duplicates(posts: List[Post]) -> dict:
    """Wortgleiche Beitraege zusammenfassen: {Vertreter (fruehester Beitrag): [alle Beitraege der Gruppe]}."""
    groups: dict = defaultdict(list)
    singles = []
    for p in sorted(posts, key=lambda p: _utc(p.published_at)):
        k = _dup_key(p)
        (groups[k] if k else singles).append(p)
    out = {g[0]: g for g in groups.values()}
    out.update({p: [p] for p in singles})
    return out


def _channels(group: List[Post]) -> int:
    return len({f"{p.source}:{p.channel_or_account}" for p in group})


def select_posts(posts: List[Post], limit: int = MAX_POSTS_IN_PROMPT, groups: Optional[dict] = None) -> List[Post]:
    """Hoechstens `limit` Beitraege. Zuerst (bis PRIORITY_SHARE) von der Triage als relevant markierte
    Beitraege und Kampagnen (wortgleich auf mehreren Kanaelen, die groessten zuerst), danach reihum ueber
    die Kanaele, je Kanal die neuesten. So verdraengt weder ein einzelner Kanal (z.B. 20 Bundestags-
    Drucksachen) die Presse, noch fallen die aktuellsten Beitraege weg."""
    if len(posts) <= limit:
        return sorted(posts, key=lambda p: _utc(p.published_at))
    groups = groups or {}
    newest_first = sorted(posts, key=lambda p: _utc(p.published_at), reverse=True)
    prio = [p for p in newest_first if getattr(p, "agent_relevant", None)]
    prio_ids = {id(p) for p in prio}
    campaigns = sorted((p for p in posts if id(p) not in prio_ids and _channels(groups.get(p, [p])) > 1),
                       key=lambda p: -_channels(groups[p]))
    picked: List[Post] = (prio + campaigns)[:int(limit * PRIORITY_SHARE)]
    taken = set(id(p) for p in picked)
    by_channel: dict = defaultdict(list)
    for p in newest_first:
        if id(p) not in taken:
            by_channel[f"{p.source}:{p.channel_or_account}"].append(p)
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

    max_posts, max_chars = limits()
    scopes = []
    for land in bundeslaender:
        posts = _unsummarized_posts(db, land, since=now - timedelta(days=CATCHUP_DAYS))
        for day, day_posts in sorted(_bucket_posts(posts, target_date, now).items()):
            if day != target_date:
                # Verpasster Tag: nur nachholen, wenn es dafuer noch keine Presseschau gibt.
                exists = db.scalar(select(DailySummary.id).where(
                    DailySummary.summary_date == day,
                    DailySummary.bundesland.is_(None) if land is None else DailySummary.bundesland == land,
                ).limit(1).execution_options(entwuerfe=True))
                if exists:
                    continue
            groups = group_duplicates(day_posts)
            chosen = select_posts(list(groups), max_posts, groups)
            scopes.append({"bundesland": land, "posts": chosen, "date": day, "fresh": day == target_date,
                           "dups": {p.id: _channels(groups[p]) for p in chosen if len(groups[p]) > 1},
                           "covered": [q for p in chosen for q in groups[p]],
                           "overview": overview(day_posts, groups, len(chosen), land is None),
                           "total": len(day_posts)})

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
                scope["posts"], None if scope["fresh"] else scope["date"], dups=scope["dups"],
                overview_text=scope["overview"], max_chars=max_chars)}],
        }
        for i, scope in enumerate(scopes)
    ]
    results = _run_requests(batch_requests)

    created = []
    missing = 0
    for i, scope in enumerate(scopes):
        text = results.get(f"summary-{i}")
        if not text:
            logger.warning("Kein Ergebnis fuer %s (%s, %d Posts)",
                           scope["date"], scope["bundesland"] or "Bund", len(scope["posts"]))
            missing += 1
            continue
        summary = DailySummary(
            summary_date=scope["date"],
            bundesland=scope["bundesland"],
            post_count=len(scope["covered"]),
            total_count=scope["total"],
            summary_text=text,
            entwurf=True,              # erst nach Freigabe unter /admin/redaktion oeffentlich
        )
        db.add(summary)
        db.flush()
        for post in scope["covered"]:
            db.add(SummaryItem(summary_id=summary.id, post_id=post.id))
        logger.info(
            "Zusammenfassung erstellt: %s (%s), %d von %d Posts im Wortlaut (%d Texte)",
            scope["date"], scope["bundesland"] or "Bund", len(scope["covered"]), scope["total"], len(scope["posts"])
        )
        created.append(summary)

    db.commit()
    if missing:
        # Job soll als fehlgeschlagen enden (Benachrichtigung, /admin/health) -- erzeugte Presseschauen sind gespeichert
        raise SummaryIncomplete(f"{missing} von {len(scopes)} Presseschauen ohne Ergebnis")
    return created


class SummaryIncomplete(RuntimeError):
    pass


def _run_requests(requests: list) -> dict:
    """Bei Anthropic: direkte Aufrufe (Ergebnis sofort; die Batch-API brauchte teils ueber 30 Minuten),
    nur was dabei scheitert, geht anschliessend in einen Batch. Kostet bei einer Handvoll Presseschauen
    pro Tag wenige Cent mehr als der Batch-Rabatt spart. Bei Ollama wie bisher."""
    from app.llm_batch import _provider_for
    if _provider_for("default") != "anthropic":
        return submit_and_wait(requests)
    results = run_anthropic_direct(requests, max_workers=3, timeout=300)
    rest = [r for r in requests if not results.get(r["custom_id"])]
    if rest:
        logger.info("%d Presseschau-Anfragen ohne Sofort-Ergebnis -> Batch", len(rest))
        results.update({k: v for k, v in submit_and_wait(rest).items() if v})
    return results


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


def overview(posts: List[Post], groups: dict, detailed: int, with_laender: bool = True) -> str:
    """Zahlen zu allen Beitraegen des Zeitraums -- auch zu denen, die nicht im Wortlaut im Prompt stehen."""
    from app.stats_public import BUNDESLAND_NAME
    n = len(posts)
    src = Counter(p.source for p in posts)
    chan = Counter(f"{p.source}:{p.channel_or_account}" for p in posts)
    kw = Counter(k.strip().lower() for p in posts for k in (p.matched_keywords or "").split(",") if k.strip())
    relevant = sum(1 for p in posts if getattr(p, "agent_relevant", None))
    camps = sorted((g for g in groups.values() if _channels(g) > 1), key=lambda g: -_channels(g))
    L = [f"## Ueberblick (alle {n} Beitraege)",
         "- Quellen: " + ", ".join(f"{k} {v}" for k, v in src.most_common()),
         "- Aktivste Kanaele: " + ", ".join(f"{k} ({v})" for k, v in chan.most_common(10))]
    if kw:
        L.append("- Haeufigste Stichworte: " + ", ".join(f"{k} ({v})" for k, v in kw.most_common(12)))
    if with_laender:
        bl = Counter(p.bundesland for p in posts if p.bundesland)
        if bl:
            L.append("- Bundeslaender: " + ", ".join(f"{BUNDESLAND_NAME.get(k, k)} {v}" for k, v in bl.most_common(8)))
    if relevant:
        L.append(f"- Von der Vorpruefung als auffaellig markiert: {relevant}")
    if camps:
        L.append(f"- Wortgleiche Kampagnen (auf mehreren Kanaelen): {len(camps)}, groesste: " + "; ".join(
            f"{_channels(g)} Kanaele: \"{html_to_text(g[0].text)[:100].strip()}…\"" for g in camps[:3]))
    L.append(f"- Im Wortlaut unten: {detailed} Texte")
    return "\n".join(L)


def _build_prompt(posts: List[Post], day: Optional[date] = None, dups: Optional[dict] = None,
                  overview_text: str = "", max_chars: int = MAX_CHARS_PER_POST) -> str:
    dups = dups or {}
    by_channel: dict = defaultdict(list)
    for post in posts:
        by_channel[f"{post.source}:{post.channel_or_account}"].append(post)
    sections = []
    for channel, channel_posts in by_channel.items():
        tag = " [Umfeld-Medium]" if all(getattr(p, "category", None) == "umfeld" for p in channel_posts) else ""
        lines = [f"### {channel}{tag} ({len(channel_posts)} Beitraege)"]
        for p in channel_posts:
            mark = f" [wortgleich auf {dups[p.id]} Kanaelen]" if dups.get(p.id) else ""
            lines.append(f"- [{p.published_at:%Y-%m-%d %H:%M}]{mark} {html_to_text(p.text)[:max_chars]}")
        sections.append("\n".join(lines))
    intro = (f"{len(posts)} Beitraege vom {day:%d.%m.%Y}. " if day
             else f"{len(posts)} Beitraege aus den letzten 24 Stunden. ")
    head = intro + "Erstelle eine vollstaendige Zusammenfassung.\n\n"
    if overview_text:
        head += overview_text + "\n\n## Beitraege im Wortlaut (Auswahl)\n\n"
    return head + "\n\n".join(sections)

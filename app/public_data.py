"""Abfragen fuer die Seiten /abstimmungen, /werbung und /kommunen (nur Lesen)."""
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

VOTE_LABEL = {"yes": "Ja", "no": "Nein", "abstain": "Enthaltung", "no_show": "nicht abgestimmt"}


# ── Abstimmungen ─────────────────────────────────────────────────────────────

def abstimmungen(db: Session, parlament: str = "", limit: int = 60) -> dict:
    from app.models import AwPoll, AwVote
    parliaments = [p for (p,) in db.execute(select(AwPoll.parliament).distinct().order_by(AwPoll.parliament))]
    q = select(AwPoll).order_by(AwPoll.poll_date.desc().nullslast(), AwPoll.id.desc()).limit(limit)
    if parlament:
        q = q.where(AwPoll.parliament == parlament)
    polls = list(db.scalars(q))
    counts = defaultdict(Counter)
    voters = defaultdict(lambda: defaultdict(list))
    if polls:
        for pid, vote, name in db.execute(select(AwVote.poll_id, AwVote.vote, AwVote.name)
                                          .where(AwVote.poll_id.in_([p.id for p in polls]))):
            counts[pid][vote] += 1
            voters[pid][vote].append(name)
    rows = []
    for p in polls:
        c = counts[p.id]
        cast = {k: c[k] for k in ("yes", "no", "abstain")}
        line = max(cast, key=cast.get) if any(cast.values()) else None
        # Abweichler: wer mit Ja/Nein/Enthaltung anders stimmt als die Mehrheit der Fraktion
        dissent = sorted(n for k in cast if k != line for n in voters[p.id][k]) if line else []
        rows.append({"poll": p, "counts": {k: c[k] for k in ("yes", "no", "abstain", "no_show")},
                     "line": VOTE_LABEL.get(line) if line else None, "dissent": dissent})
    return {"rows": rows, "parliaments": parliaments, "parlament": parlament}


def nebeneinkuenfte(db: Session, limit: int = 40) -> dict:
    from app.collectors.abgeordnetenwatch import INCOME_LEVELS, INTERVALS
    from app.models import AwSidejob
    jobs = list(db.scalars(select(AwSidejob).where(AwSidejob.income_level.is_not(None))
                           .order_by(AwSidejob.income_level.desc(), AwSidejob.name).limit(limit)))
    per_person = db.execute(select(AwSidejob.name, func.count(AwSidejob.id)).group_by(AwSidejob.name)
                            .order_by(func.count(AwSidejob.id).desc()).limit(15)).all()
    total = db.scalar(select(func.count(AwSidejob.id))) or 0
    return {
        "jobs": [{"j": j, "level": INCOME_LEVELS[j.income_level] if 0 <= j.income_level < len(INCOME_LEVELS) else "?",
                  "interval": INTERVALS.get(j.interval or "", "")} for j in jobs],
        "per_person": per_person, "total": total,
    }


# ── Werbung ──────────────────────────────────────────────────────────────────

def werbung(db: Session, tage: int = 90, limit: int = 40) -> dict:
    from app.collectors.meta_ads import library_url
    from app.models import MetaAd
    since = datetime.now(timezone.utc) - timedelta(days=tage)
    ads = list(db.scalars(select(MetaAd).where(MetaAd.start_at >= since).order_by(MetaAd.start_at.desc())))
    smin = sum(a.spend_min or 0 for a in ads)
    smax = sum(a.spend_max or a.spend_min or 0 for a in ads)
    reach = sum(a.impressions_min or 0 for a in ads)
    pages = defaultdict(lambda: {"n": 0, "min": 0, "max": 0, "reach": 0})
    regions = Counter()
    for a in ads:
        p = pages[a.page_name]
        p["n"] += 1
        p["min"] += a.spend_min or 0
        p["max"] += a.spend_max or a.spend_min or 0
        p["reach"] += a.impressions_min or 0
        # Gewicht: Ausgaben (alte politische Anzeigen) oder sonst die Reichweite (EU-Daten seit Okt. 2025)
        mid = ((a.spend_min or 0) + (a.spend_max or a.spend_min or 0)) / 2 or (a.impressions_min or 0) or 1
        for region, share in json.loads(a.regions or "[]"):
            regions[region] += mid * share
    top_regions = regions.most_common(10)
    top_value = top_regions[0][1] if top_regions else 0
    return {
        "tage": tage, "anzahl": len(ads), "spend_min": smin, "spend_max": smax, "reach": reach,
        "has_spend": smax > 0,
        "seiten": sorted(pages.items(), key=lambda kv: (-kv[1]["max"], -kv[1]["reach"]))[:15],
        "regionen": [(r, round(v / top_value * 100) if top_value else 0) for r, v in top_regions],
        "anzeigen": [{"ad": a, "url": library_url(a.id)} for a in ads[:limit]],
        "currency": next((a.currency for a in ads if a.currency), "EUR"),
    }


# ── Kommunen ─────────────────────────────────────────────────────────────────

def kommunen(db: Session, kommune: str = "", limit: int = 100) -> dict:
    from app.models import CouncilPaper
    bodies = db.execute(select(CouncilPaper.body_name, func.count(CouncilPaper.id))
                        .group_by(CouncilPaper.body_name).order_by(func.count(CouncilPaper.id).desc())).all()
    q = select(CouncilPaper).order_by(CouncilPaper.paper_date.desc().nullslast(), CouncilPaper.first_seen.desc()).limit(limit)
    if kommune:
        q = q.where(CouncilPaper.body_name == kommune)
    papers = list(db.scalars(q))
    types = Counter(p.paper_type or "sonstige" for p in papers)
    return {"papers": papers, "bodies": bodies, "kommune": kommune, "types": types.most_common(6)}


# ── Reaktionen ───────────────────────────────────────────────────────────────

def reaktionen(db: Session, tage: int = 7, limit: int = 40) -> dict:
    """Beitraege mit der groessten Resonanz (Likes, Reposts, Antworten) und aktive Viral-Alarme."""
    from app.models import Post, PostReaction
    since = datetime.now(timezone.utc) - timedelta(days=tage)
    score = (func.coalesce(PostReaction.like_count, 0) + 2 * func.coalesce(PostReaction.retweet_count, 0)
             + func.coalesce(PostReaction.reply_count, 0))
    top = db.execute(select(Post, PostReaction).join(PostReaction, PostReaction.post_id == Post.id)
                     .where(Post.published_at >= since).where(Post.is_filtered_out.is_(False))
                     .order_by(score.desc()).limit(limit)).all()
    viral = db.execute(select(Post, PostReaction).join(PostReaction, PostReaction.post_id == Post.id)
                       .where(PostReaction.is_viral_alert.is_(True)).where(Post.published_at >= since)
                       .order_by(Post.published_at.desc()).limit(20)).all()
    totals = db.execute(select(func.count(PostReaction.id), func.sum(PostReaction.like_count),
                               func.sum(PostReaction.retweet_count), func.sum(PostReaction.reply_count))
                        .join(Post, PostReaction.post_id == Post.id).where(Post.published_at >= since)).one()
    by_channel = db.execute(select(Post.channel_or_account, func.count(Post.id), func.sum(score))
                            .join(PostReaction, PostReaction.post_id == Post.id).where(Post.published_at >= since)
                            .group_by(Post.channel_or_account).order_by(func.sum(score).desc()).limit(10)).all()
    return {"tage": tage, "top": top, "viral": viral, "kanaele": by_channel,
            "summe": {"posts": totals[0] or 0, "likes": totals[1] or 0, "reposts": totals[2] or 0, "antworten": totals[3] or 0}}

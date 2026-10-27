"""Kandidaten in die Review-Warteschlange schreiben (mit Dedupe)."""
import logging
import re
from collections import Counter
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.discovery.links import Found
from app.models import CandidateSource, MonitoredChannel, YoutubeChannel

logger = logging.getLogger(__name__)


def handle_of(found_url: str, kind: str) -> str:
    """Handle so wie MonitoredChannel/YoutubeChannel ihn speichern."""
    if kind == "telegram":
        return found_url.rsplit("/", 1)[-1]
    if kind == "youtube":
        tail = found_url.rsplit("/", 1)[-1]
        return tail  # "@handle" oder "UCxxxx"
    return found_url


def _known(db: Session) -> tuple:
    urls = {u.lower() for u in db.scalars(select(CandidateSource.url))}  # inkl. abgelehnter
    monitored = {(k, h.lower()) for k, h in db.execute(select(MonitoredChannel.kind, MonitoredChannel.handle))}
    yt = {c.lower() for c in db.scalars(select(YoutubeChannel.channel_id))}
    return urls, monitored, yt


def _nitter_base() -> str:
    from app.config import get_settings
    for inst in get_settings().nitter_instance_list:
        if re.match(r"^https?://[A-Za-z0-9.-]+(:\d+)?/?$", inst):
            return inst.rstrip("/")
    return ""


def as_collectable(f: Found, nitter: str) -> Found:
    """X-Profile kann der Monitor nur ueber Nitter lesen: als RSS-Kandidat anlegen, dann ist er freigebbar."""
    if f.platform == "x" and nitter:
        handle = f.url.rstrip("/").rsplit("/", 1)[-1]
        return Found(f"{nitter}/{handle}/rss", "rss", f"{f.reason} (X @{handle} via Nitter)", "x")
    return f


def propose(db: Session, items: Iterable, dry_run: bool = False) -> Counter:
    """Legt neue Kandidaten an. Gibt Zaehler {neu, bekannt} pro kind zurueck."""
    urls, monitored, yt = _known(db)
    nitter = _nitter_base()
    stats: Counter = Counter()
    for orig in items:
        f = as_collectable(orig, nitter)
        if orig.url.lower() in urls and orig is not f:     # frueher als x.com-Link abgelehnt -> nicht als Nitter-Feed wiederkommen
            stats[f"{f.platform or f.kind}:bekannt"] += 1
            continue
        h = handle_of(f.url, f.kind).lower()
        already = (
            f.url.lower() in urls
            or (f.kind in ("telegram", "rss") and (f.kind, h) in monitored)
            or (f.kind == "youtube" and h in yt)
        )
        if already:
            stats[f"{f.platform or f.kind}:bekannt"] += 1
            continue
        urls.add(f.url.lower())
        stats[f"{f.platform or f.kind}:neu"] += 1
        logger.info("Kandidat [%s] %s -- %s", f.kind, f.url, f.reason)
        if not dry_run:
            db.add(CandidateSource(url=f.url, kind=f.kind, reason=f.reason[:1000]))
    if not dry_run:
        db.commit()
    return stats

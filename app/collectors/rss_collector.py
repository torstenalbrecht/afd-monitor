import logging
import re
from datetime import datetime, timedelta, timezone
from time import mktime
from typing import Optional
from urllib.parse import urlparse

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import feedparser
import httpx

from app.collectors.base import BaseCollector, RawItem
from app.config import get_settings

logger = logging.getLogger(__name__)

# feedparser.parse(url) laedt selbst und OHNE Zeitgrenze -> ein haengender Server blockierte den ganzen Lauf.
# Jetzt: eigener Abruf mit Zeitgrenze, mehrere Feeds parallel, je Host aber hoechstens HOST_LIMIT gleichzeitig
# (schont die eigene Nitter-Instanz und damit die X-Konten dahinter).
FETCH_TIMEOUT = httpx.Timeout(20.0, connect=8.0)
WORKERS = 8
HOST_LIMIT = 2
HOST_FAIL_LIMIT = 4      # so viele Fehler in Folge auf einem Server -> Rest dieses Servers fuer diesen Lauf ueberspringen
MAX_FEED_BYTES = 5_000_000
UA = "Mozilla/5.0 (compatible; afd-monitor/1.0; +https://afd-monitor.de)"
_VALID_URL = re.compile(r"^https?://[^\s/]+(/\S*)?$")


def _handle_from_feed_url(feed_url: str) -> Optional[str]:
    """Extrahiert den Twitter/Nitter-Handle aus einer Feed-URL.

    https://nitter.example.com/Alice_Weidel/rss -> alice_weidel
    Gibt None zurueck fuer Nicht-Nitter-URLs.
    """
    m = re.search(r"/([^/]+)/rss$", feed_url, re.IGNORECASE)
    if m:
        return m.group(1).lower()
    return None


class _HostSkipped(Exception):
    pass


class RSSCollector(BaseCollector):
    source_name = "rss"

    def __init__(self, lookback_hours: int = 25):
        self.settings = get_settings()
        self.lookback_hours = lookback_hours

    def collect(self) -> list:
        from app.db import SessionLocal
        from app.regions import get_active_channels

        db = SessionLocal()
        try:
            channel_rows = get_active_channels(db, "rss")
            # Bundesland-Zuordnung aus DB direkt mitladen:
            # Key: feed-URL, Value: bundesland (oder None)
            feed_bundesland = {ch.handle: ch.bundesland for ch in channel_rows}
            self._feed_category = {ch.handle: getattr(ch, "category", None) for ch in channel_rows}
            feeds = list(feed_bundesland.keys())
        finally:
            db.close()

        # Feeds aus .env als Ergaenzung (statisch konfigurierte Feeds)
        for f in self.settings.rss_feed_list:
            if f not in feed_bundesland:
                feed_bundesland[f] = None
                feeds.append(f)
        feeds = list(dict.fromkeys(feeds))  # Duplikate entfernen

        cutoff = datetime.now(timezone.utc) - timedelta(hours=self.lookback_hours)
        invalid = [f for f in feeds if not _VALID_URL.match(f)]
        if invalid:
            logger.warning("RSS: %d ungueltige Feed-Adressen uebersprungen (in /admin/channels korrigieren): %s",
                           len(invalid), "; ".join(invalid[:5]))
        feeds = [f for f in feeds if _VALID_URL.match(f)]

        started = time.monotonic()
        host_locks: dict = {}
        lock_guard = threading.Lock()

        def host_sem(url):
            host = (urlparse(url).hostname or "").lower()
            with lock_guard:
                return host_locks.setdefault(host, threading.Semaphore(HOST_LIMIT))

        host_fails: dict = {}
        tripped: set = set()

        def host_of(url):
            return (urlparse(url).hostname or "").lower()

        def one(feed_url):
            host = host_of(feed_url)
            if host in tripped:
                raise _HostSkipped(host)
            bl = feed_bundesland.get(feed_url)
            cat = getattr(self, "_feed_category", {}).get(feed_url)
            cat = cat if cat and cat != "partei" else None
            t0 = time.monotonic()
            with host_sem(feed_url):
                if host in tripped:                       # waehrend des Wartens abgeschaltet
                    raise _HostSkipped(host)
                try:
                    result = self._collect_feed(feed_url, cutoff, bl, cat)
                except Exception:
                    with lock_guard:
                        host_fails[host] = host_fails.get(host, 0) + 1
                        if host_fails[host] >= HOST_FAIL_LIMIT and host not in tripped:
                            tripped.add(host)
                            logger.warning("RSS: %s antwortet nicht (%d Fehler in Folge) -- restliche Feeds dieses "
                                           "Servers in diesem Lauf uebersprungen", host, host_fails[host])
                    raise
                with lock_guard:
                    host_fails[host] = 0
            return feed_url, result, time.monotonic() - t0

        items, failed, slow, skipped = [], [], [], []
        reasons: dict = {}
        with httpx.Client(timeout=FETCH_TIMEOUT, follow_redirects=True, headers={"User-Agent": UA}) as client:
            self._client = client
            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                futures = {pool.submit(one, f): f for f in feeds}
                for fut in as_completed(futures):
                    feed_url = futures[fut]
                    try:
                        _, result, secs = fut.result()
                        items.extend(result)
                        if secs > 10:
                            slow.append((secs, feed_url))
                    except _HostSkipped:
                        skipped.append(feed_url)
                    except Exception as e:
                        failed.append(feed_url)
                        code = getattr(getattr(e, "response", None), "status_code", None)
                        why = f"HTTP {code}" if code else type(e).__name__
                        key = (host_of(feed_url), why)
                        reasons[key] = reasons.get(key, 0) + 1
                        logger.debug("Fehler bei Feed %s: %s", feed_url, why)
        slow.sort(reverse=True)
        logger.info("RSS: %d neue Items aus %d Feeds in %.0f s (%d fehlgeschlagen, %d uebersprungen)%s", len(items),
                    len(feeds), time.monotonic() - started, len(failed), len(skipped),
                    ("; langsam: " + ", ".join(f"{u} {t:.0f}s" for t, u in slow[:5])) if slow else "")
        if reasons:
            logger.warning("RSS-Fehler nach Server: " + "; ".join(
                f"{h} {why} x{n}" for (h, why), n in sorted(reasons.items(), key=lambda kv: -kv[1])[:8]))
        return items

    def _fetch(self, feed_url: str) -> bytes:
        client = getattr(self, "_client", None)
        own = client is None
        client = client or httpx.Client(timeout=FETCH_TIMEOUT, follow_redirects=True, headers={"User-Agent": UA})
        try:
            r = client.get(feed_url)
            r.raise_for_status()
            return r.content[:MAX_FEED_BYTES]
        finally:
            if own:
                client.close()

    def _collect_feed(self, feed_url: str, cutoff: datetime, bundesland: Optional[str],
                      category: Optional[str] = None) -> list:
        parsed = feedparser.parse(self._fetch(feed_url))
        collected = []
        for entry in parsed.entries:
            published = self._entry_datetime(entry)
            if published is None or published < cutoff:
                continue
            summary = getattr(entry, "summary", "") or ""
            collected.append(RawItem(
                source=self.source_name,
                source_id=entry.get("id", entry.link),
                channel_or_account=parsed.feed.get("title", feed_url),
                author_display_name=entry.get("author"),
                text=f"{entry.title}\n\n{summary}".strip(),
                url=entry.link,
                published_at=published,
                bundesland=bundesland,
                category=category,
            ))
        return collected

    @staticmethod
    def _entry_datetime(entry) -> Optional[datetime]:
        ts = getattr(entry, "published_parsed", None) or getattr(entry, "updated_parsed", None)
        if ts is None:
            return None
        return datetime.fromtimestamp(mktime(ts), tz=timezone.utc)


# Compat-Alias fuer Tests und externe Aufrufe
def collect_rss(db=None, lookback_hours: int = 25) -> list:
    """Convenience-Wrapper um RSSCollector.collect()."""
    collector = RSSCollector(lookback_hours=lookback_hours)
    return collector.collect()

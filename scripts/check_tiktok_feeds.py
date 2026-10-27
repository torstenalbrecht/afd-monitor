"""Prueft ob TikTok-Feeds via RSS-Bridge erreichbar und befuellt sind.

Kein eigener Collector noetig -- TikTok laeuft ueber rss_collector.py.
Dieses Script prueft nur die Feed-URLs in monitored_channels.

Ausfuehren mit:
  docker compose run --rm app python3 scripts/check_tiktok_feeds.py
"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import feedparser
from sqlalchemy import select
from app.db import SessionLocal
from app.models import MonitoredChannel, Post

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def check_feeds(db):
    # Alle RSS-Kanaele die auf RSS-Bridge zeigen
    from app.config import get_settings
    s = get_settings()
    rssbridge = getattr(s, "rssbridge_url", "").rstrip("/")

    channels = db.scalars(
        select(MonitoredChannel)
        .where(MonitoredChannel.kind == "rss")
        .where(MonitoredChannel.active == True)
    ).all()

    tiktok_channels = [c for c in channels if "TikTok" in (c.handle or "")]

    if not tiktok_channels:
        print("\n⚠️  Keine TikTok-Feeds in monitored_channels gefunden.")
        print("   Unter /admin/channels → RSS-Feed hinzufügen:")
        if rssbridge:
            print(f"   {rssbridge}/?action=display&bridge=TikTok&username=HANDLE&format=Atom")
        else:
            print("   RSSBRIDGE_URL in .env setzen!")
        return

    print(f"\n📋 {len(tiktok_channels)} TikTok-Feed(s) gefunden:\n")

    for ch in tiktok_channels:
        url = ch.handle
        try:
            feed = feedparser.parse(url)
            status = feed.get("status", "?")
            entries = len(feed.entries)

            # Posts in DB zählen
            post_count = db.scalar(
                select(Post)
                .where(Post.channel_or_account.contains("tiktok"))
                .where(Post.source == "rss")
            ) or 0

            if status in (200, 301, 302) and entries > 0:
                print(f"  ✅ {url}")
                print(f"     Status: {status} | Einträge: {entries}")
                if feed.entries:
                    latest = feed.entries[0]
                    print(f"     Neuester: {latest.get('title','?')[:60]}")
            elif entries == 0:
                print(f"  ⚠️  {url}")
                print(f"     Status: {status} | Leer -- TikTok blockiert RSS-Bridge?")
            else:
                print(f"  ❌ {url}")
                print(f"     Status: {status} | Nicht erreichbar")
        except Exception as e:
            print(f"  ❌ {url}")
            print(f"     Fehler: {e}")
        print()


if __name__ == "__main__":
    db = SessionLocal()
    try:
        check_feeds(db)
    finally:
        db.close()

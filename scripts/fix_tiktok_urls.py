"""Korrigiert falsch gespeicherte TikTok-Feed-URLs in monitored_channels.

Problem: URL enthält "Mutzurwahrheit90=HANDLE" statt "username=Mutzurwahrheit90"
Ursache: Beim Anlegen wurde der Handle als Parameter-Name statt als Wert gesetzt.

Ausfuehren mit:
  docker compose run --rm app python3 scripts/fix_tiktok_urls.py
"""
import sys, re
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select
from app.db import SessionLocal
from app.models import MonitoredChannel
from app.config import get_settings

db = SessionLocal()
try:
    s = get_settings()
    rssbridge = getattr(s, "rssbridge_url", "").rstrip("/")

    channels = db.scalars(
        select(MonitoredChannel)
        .where(MonitoredChannel.kind == "rss")
        .where(MonitoredChannel.active == True)
    ).all()

    fixed = 0
    for ch in channels:
        url = ch.handle or ""
        if "TikTok" not in url:
            continue

        # Erkennt falsche URLs wie: ...&Mutzurwahrheit90=HANDLE&...
        # Korrekt wäre: ...&username=Mutzurwahrheit90&...
        m = re.search(r'[&?]([^&=]+)=HANDLE', url)
        if m:
            wrong_handle = m.group(1)
            correct_url = re.sub(
                rf'[&?]{re.escape(wrong_handle)}=HANDLE',
                f'&username={wrong_handle}',
                url
            )
            print(f"Korrigiere: {url}")
            print(f"       → {correct_url}")
            ch.handle = correct_url
            fixed += 1

    if fixed:
        db.commit()
        print(f"\n✅ {fixed} URL(s) korrigiert")
    else:
        # Prüfe ob username-Parameter fehlt
        for ch in channels:
            url = ch.handle or ""
            if "TikTok" in url and "username=" not in url:
                print(f"⚠️  Unbekanntes URL-Format: {url}")
        print("Keine URLs zum Korrigieren gefunden -- prüfe Format manuell")

finally:
    db.close()

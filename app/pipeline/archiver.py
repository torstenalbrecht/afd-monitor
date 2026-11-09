"""Archiv-Pipeline: Screenshots und Löschungserkennung.

Läuft täglich und:
1. Erstellt Screenshots von Posts mit öffentlicher URL (Playwright)
2. Prüft ob bereits archivierte Posts noch erreichbar sind
3. Sendet Posts an die Wayback Machine (archive.org)
4. Markiert gelöschte Posts

Screenshots werden gespeichert unter: /app/data/archives/screenshots/YYYY-MM/post-ID.png
(docker-compose bindet ./data/archives dort ein; anderer Ort ueber ARCHIVE_SCREENSHOT_DIR).
Ist der Ordner nicht beschreibbar, laufen Wayback-Einreichung und Loeschungspruefung trotzdem.
"""
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import Post

logger = logging.getLogger(__name__)

SCREENSHOT_DIR = Path(os.getenv("ARCHIVE_SCREENSHOT_DIR", "/app/data/archives/screenshots"))
_dir_warned = False
ARCHIVE_BATCH  = 20   # Posts pro Durchlauf (Wayback Machine Rate-Limit)
TIMEOUT_PAGE   = 20   # Sekunden für Playwright


def _screenshot_path(post_id: str, date: datetime) -> Optional[Path]:
    """Zielpfad fuer den Screenshot -- None, wenn der Ordner nicht angelegt werden kann (dann ohne Screenshot)."""
    global _dir_warned
    month_dir = SCREENSHOT_DIR / date.strftime("%Y-%m")
    try:
        month_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        if not _dir_warned:
            logger.warning("Screenshot-Ordner %s nicht beschreibbar (%s) -- archiviere ohne Screenshots",
                           SCREENSHOT_DIR, exc.strerror or type(exc).__name__)
            _dir_warned = True
        return None
    return month_dir / f"{post_id}.png"


def _take_screenshot(url: str, out_path: Path) -> bool:
    """Erstellt Screenshot einer URL via Playwright."""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
            ctx  = browser.new_context(
                viewport={"width": 1280, "height": 900},
                user_agent="Mozilla/5.0 (compatible; AfD-Monitor-Archive/1.0)",
            )
            page = ctx.new_page()
            page.goto(url, wait_until="networkidle", timeout=TIMEOUT_PAGE * 1000)
            page.screenshot(path=str(out_path), full_page=True)
            browser.close()
        return True
    except Exception as e:
        logger.warning("Screenshot fehlgeschlagen %s: %s", url, e)
        return False


def _submit_to_wayback(url: str) -> str | None:
    """Sendet URL an archive.org Wayback Machine mit Retry bei 429."""
    for attempt in range(3):
        try:
            if attempt > 0:
                wait = 10 * attempt  # 10s, 20s
                logger.info("Wayback Machine: warte %ds (Versuch %d)", wait, attempt+1)
                time.sleep(wait)
            r = httpx.post(
                "https://web.archive.org/save/",
                data={"url": url, "capture_all": "on"},
                headers={"User-Agent": "AfD-Monitor-Archive/1.0"},
                timeout=30,
                follow_redirects=True,
            )
            if r.status_code == 429:
                logger.info("Wayback Machine 429 -- warte und retry")
                continue
            if r.status_code in (200, 302):
                loc = r.headers.get("Content-Location") or r.headers.get("location", "")
                if loc:
                    return f"https://web.archive.org{loc}" if loc.startswith("/") else loc
            return None
        except Exception as e:
            logger.debug("Wayback Machine Fehler für %s: %s", url, e)
    return None


def _check_url_alive(url: str) -> bool:
    """Prüft ob eine URL noch erreichbar ist."""
    try:
        r = httpx.head(url, timeout=10, follow_redirects=True,
                       headers={"User-Agent": "Mozilla/5.0"})
        return r.status_code < 400
    except Exception:
        return False


def archive_new_posts(db: Session, limit: int = ARCHIVE_BATCH) -> int:
    """Archiviert Posts die noch kein Archiv haben."""
    # Posts mit URL die noch nicht archiviert wurden
    result = db.execute(text("""
        SELECT p.id, p.url, p.published_at, p.source, p.channel_or_account
        FROM posts p
        LEFT JOIN post_archives pa ON pa.post_id = p.id
        WHERE p.url IS NOT NULL
          AND p.is_filtered_out = false
          AND pa.id IS NULL
          AND p.published_at >= NOW() - INTERVAL '30 days'
        ORDER BY p.published_at DESC
        LIMIT :limit
    """), {"limit": limit})
    posts = result.fetchall()

    archived = 0
    for row in posts:
        post_id, url, pub_date, source, channel = row
        pub_date = pub_date or datetime.now(timezone.utc)

        screenshot_path = _screenshot_path(str(post_id), pub_date)
        screenshot_ok   = bool(screenshot_path) and _take_screenshot(url, screenshot_path)
        archive_url     = _submit_to_wayback(url)

        db.execute(text("""
            INSERT INTO post_archives
              (post_id, original_url, screenshot_path, archive_org_url,
               is_deleted, archived_at)
            VALUES
              (:post_id, :url, :screenshot_path, :archive_url,
               false, NOW())
            ON CONFLICT DO NOTHING
        """), {
            "post_id":         str(post_id),
            "url":             url,
            "screenshot_path": str(screenshot_path) if screenshot_ok else None,
            "archive_url":     archive_url,
        })
        archived += 1
        time.sleep(3)  # Wayback Machine erlaubt ca. 1 req/3s

    if archived:
        db.commit()
    logger.info("Archiviert: %d neue Posts", archived)
    return archived


def check_deleted_posts(db: Session, limit: int = 100) -> int:
    """Prüft ob archivierte Posts noch erreichbar sind."""
    result = db.execute(text("""
        SELECT pa.id, pa.post_id, pa.original_url
        FROM post_archives pa
        WHERE pa.is_deleted = false
          AND pa.original_url IS NOT NULL
          AND (pa.archived_at < NOW() - INTERVAL '7 days')
        ORDER BY pa.archived_at ASC
        LIMIT :limit
    """), {"limit": limit})
    rows = result.fetchall()

    deleted = 0
    for archive_id, post_id, url in rows:
        if not _check_url_alive(url):
            db.execute(text("""
                UPDATE post_archives
                SET is_deleted = true,
                    deletion_detected_at = NOW()
                WHERE id = :id
            """), {"id": str(archive_id)})
            logger.info("Gelöscht erkannt: %s", url)
            deleted += 1
        time.sleep(0.5)

    if deleted:
        db.commit()
    logger.info("Löschungsprüfung: %d von %d Posts nicht mehr erreichbar",
                deleted, len(rows))
    return deleted

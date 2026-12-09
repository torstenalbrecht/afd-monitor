"""Archiv-Pipeline: Screenshots, Wayback Machine (archive.org) und Loeschungserkennung.

Je Lauf (Job archiver, alle 4 Stunden, scripts/run_archiver.py):
1. Neue Beitraege mit URL aus den letzten 30 Tagen: Screenshot (Playwright) und Einreichung bei archive.org
2. Gescheiterte Einreichungen erneut versuchen: hoechstens WAYBACK_MAX_ATTEMPTS Mal, frühestens nach RETRY_AFTER
3. Loeschpruefung reihum (die am laengsten nicht gepruefte zuerst):
   - Telegram: Einbettungs-Ansicht von t.me lesen; "Post not found" = geloescht
   - X/Twitter: wird nicht geprueft (x.com antwortet ohne Anmeldung nicht verlaesslich)
   - sonst: nur 404/410 gilt als geloescht. 403, 429, 5xx und Netzfehler sind "unklar" und aendern nichts.
Ein Zeitbudget sorgt dafuer, dass ein Lauf vor dem Timeout des Jobs endet.

Screenshots: /app/data/archives/screenshots/YYYY-MM/post-ID.png (anderer Ort: ARCHIVE_SCREENSHOT_DIR).
Ist der Ordner nicht beschreibbar, laufen Wayback-Einreichung und Loeschpruefung trotzdem.
Optional ARCHIVE_ORG_ACCESS_KEY / ARCHIVE_ORG_SECRET (archive.org/account/s3.php): hoehere Grenzen bei archive.org.
"""
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

SCREENSHOT_DIR = Path(os.getenv("ARCHIVE_SCREENSHOT_DIR", "/app/data/archives/screenshots"))
_dir_warned = False
ARCHIVE_BATCH = 20          # Vorgabe fuer Aufrufe ohne limit
TIMEOUT_PAGE = 20           # Sekunden fuer Playwright
WAYBACK_PAUSE = 3           # archive.org erlaubt ohne Schluessel etwa eine Anfrage je 3 s
WAYBACK_MAX_ATTEMPTS = 5
RETRY_AFTER = "6 hours"
UA = "AfD-Monitor-Archive/1.1 (+https://afd-monitor.de/methodik)"

DELETED, ALIVE, UNKNOWN = "deleted", "alive", "unknown"


class Budget:
    """Zeitbudget fuer einen Lauf; `left()` False = keine neue Arbeit mehr anfangen."""
    def __init__(self, minutes: float):
        self.end = time.monotonic() + minutes * 60

    def left(self) -> bool:
        return time.monotonic() < self.end


NO_LIMIT = Budget(10 ** 6)


# ── reine Funktionen (getestet) ─────────────────────────────────────────────

def platform(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower().removeprefix("www.")
    if host in ("t.me", "telegram.me"):
        return "telegram"
    if host in ("x.com", "twitter.com", "mobile.twitter.com"):
        return "x"
    return "web"


def telegram_embed_url(url: str) -> Optional[str]:
    """t.me/<kanal>/<nr> -> Einbettungs-Ansicht, die bei geloeschten Beitraegen 'Post not found' zeigt."""
    m = re.match(r"^https?://(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?([A-Za-z0-9_]{4,})/(\d+)", url or "")
    return f"https://t.me/{m.group(1)}/{m.group(2)}?embed=1&mode=tme" if m else None


def telegram_state(status: int, html: str) -> str:
    if status == 404:
        return DELETED
    if status != 200:
        return UNKNOWN
    if "tgme_widget_message_error" in html or "Post not found" in html:
        return DELETED
    if "tgme_widget_message" in html:
        return ALIVE
    return UNKNOWN


def http_state(status: int) -> str:
    if status in (404, 410):
        return DELETED
    if status < 400:
        return ALIVE
    return UNKNOWN          # 401/403 (Sperre, Anmeldung), 429, 5xx: nichts schliessen


def wayback_url(response) -> Optional[str]:
    """Archiv-URL aus der Antwort von web.archive.org/save (Header oder Ziel der Weiterleitung)."""
    loc = response.headers.get("Content-Location") or response.headers.get("location") or ""
    if loc:
        return f"https://web.archive.org{loc}" if loc.startswith("/") else loc
    final = str(getattr(response, "url", "") or "")
    return final if re.search(r"web\.archive\.org/web/\d{8,14}", final) else None


# ── Netz ────────────────────────────────────────────────────────────────────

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
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
            ctx = browser.new_context(viewport={"width": 1280, "height": 900},
                                      user_agent="Mozilla/5.0 (compatible; AfD-Monitor-Archive/1.1)")
            page = ctx.new_page()
            page.goto(url, wait_until="networkidle", timeout=TIMEOUT_PAGE * 1000)
            page.screenshot(path=str(out_path), full_page=True)
            browser.close()
        return True
    except Exception as e:
        logger.warning("Screenshot fehlgeschlagen %s: %s", url, e)
        return False


def _has_keys() -> bool:
    return bool(os.getenv("ARCHIVE_ORG_ACCESS_KEY") and os.getenv("ARCHIVE_ORG_SECRET"))


def wait_for_slot(max_wait: int = 120, get=None) -> bool:
    """Mit Schluessel: warten, bis archive.org einen freien Platz meldet (status/user -> available > 0).
    archive.org arbeitet nur wenige Auftraege eines Kontos gleichzeitig ab; wer darueber einreicht, bekommt 429."""
    if not _has_keys():
        return True
    get = get or (lambda: httpx.get("https://web.archive.org/save/status/user", headers=_wayback_headers(),
                                    timeout=20).json())
    waited = 0
    while True:
        try:
            st = get()
        except Exception:
            return True                      # Status nicht lesbar: einfach versuchen
        if st.get("available", 1) > 0:
            return True
        if st.get("daily_captures_limit") and st.get("daily_captures", 0) >= st["daily_captures_limit"]:
            return False                     # Tageskontingent erschoepft
        if waited >= max_wait:
            return False
        time.sleep(10)
        waited += 10


def _wayback_headers() -> dict:
    h = {"User-Agent": UA, "Accept": "application/json"}
    key, secret = os.getenv("ARCHIVE_ORG_ACCESS_KEY", ""), os.getenv("ARCHIVE_ORG_SECRET", "")
    if key and secret:
        h["Authorization"] = f"LOW {key}:{secret}"
    return h


class Wayback:
    """Einreichung bei archive.org mit Bremse: nach PAUSE_AFTER Fehlschlaegen in Folge (429/5xx/Netz)
    reicht der Lauf nichts mehr ein. Die Eintraege bleiben ohne Link und werden spaeter erneut versucht."""
    PAUSE_AFTER = 3

    def __init__(self):
        self.fails = 0
        self.paused = False

    def submit(self, url: str) -> Optional[str]:
        if self.paused:
            return None
        if not wait_for_slot():
            self.fails += 1
            if self.fails >= self.PAUSE_AFTER:
                self.paused = True
                logger.warning("archive.org: seit Minuten kein freier Platz -- Einreichungen im naechsten Lauf")
            return None
        found, status = _submit_to_wayback(url)
        if found or status in (200, 302, 400, 403, 404):
            self.fails = 0                      # archive.org antwortet: kein Grund zu bremsen
        else:
            self.fails += 1
            if self.fails >= self.PAUSE_AFTER:
                self.paused = True
                logger.warning("archive.org antwortet %dx nicht (zuletzt %s) -- keine Einreichungen mehr in diesem "
                               "Lauf, die Beitraege werden spaeter erneut versucht", self.fails, status or "Netzfehler")
        return found


def _submit_to_wayback(url: str):
    """Sendet die URL an die Wayback Machine. Rueckgabe (Archiv-URL oder None, letzter HTTP-Status oder None)."""
    status = None
    for attempt in range(3):
        try:
            if attempt:
                wait = 15 * attempt
                logger.info("Wayback Machine: HTTP %s, warte %ds (Versuch %d)", status or "-", wait, attempt + 1)
                time.sleep(wait)
            r = httpx.post("https://web.archive.org/save/", data={"url": url, "capture_all": "on"},
                           headers=_wayback_headers(), timeout=60, follow_redirects=True)
            status = r.status_code
            if status == 429 or status >= 500:
                continue
            if status in (200, 302):
                found = wayback_url(r)
                if found:
                    return found, status
                try:
                    job = r.json().get("job_id")
                except ValueError:
                    job = None
                if job:       # mit Schluessel: Auftrag in der Warteschlange, Schnappschuss entsteht spaeter
                    return f"https://web.archive.org/web/*/{url}", status
            return None, status
        except Exception as e:
            status = None
            logger.debug("Wayback Machine Fehler fuer %s: %s", url, e)
    return None, status


def _check(url: str) -> str:
    """Ist der Beitrag noch da? DELETED, ALIVE oder UNKNOWN (nichts aendern)."""
    kind = platform(url)
    if kind == "x":
        return UNKNOWN
    try:
        if kind == "telegram":
            embed = telegram_embed_url(url)
            if not embed:
                return UNKNOWN
            r = httpx.get(embed, timeout=15, headers={"User-Agent": "Mozilla/5.0"}, follow_redirects=True)
            return telegram_state(r.status_code, r.text)
        r = httpx.head(url, timeout=10, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code in (405, 501):          # HEAD nicht erlaubt: mit GET nachfragen
            r = httpx.get(url, timeout=15, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"})
        return http_state(r.status_code)
    except Exception:
        return UNKNOWN


# ── Ablauf ──────────────────────────────────────────────────────────────────

def archive_new_posts(db: Session, limit: int = ARCHIVE_BATCH, budget: Budget = NO_LIMIT, wb: "Wayback" = None) -> int:
    """Beitraege ohne Archiv: Screenshot und archive.org. Neueste zuerst."""
    rows = db.execute(text("""
        SELECT p.id, p.url, p.published_at
        FROM posts p
        LEFT JOIN post_archives pa ON pa.post_id = p.id
        WHERE p.url IS NOT NULL
          AND p.is_filtered_out = false
          AND pa.id IS NULL
          AND p.published_at >= NOW() - INTERVAL '30 days'
        ORDER BY p.published_at DESC
        LIMIT :limit
    """), {"limit": limit}).fetchall()

    wb = wb or Wayback()
    archived = 0
    for post_id, url, pub_date in rows:
        if not budget.left():
            logger.info("Zeitbudget erreicht, Rest im naechsten Lauf")
            break
        pub_date = pub_date or datetime.now(timezone.utc)
        path = _screenshot_path(str(post_id), pub_date)
        shot = bool(path) and _take_screenshot(url, path)
        archive_url = wb.submit(url)
        db.execute(text("""
            INSERT INTO post_archives
              (post_id, original_url, screenshot_path, archive_org_url, is_deleted, archived_at,
               wayback_attempts, wayback_tried_at)
            VALUES (:post_id, :url, :shot, :archive_url, false, NOW(), :att, NOW())
            ON CONFLICT DO NOTHING
        """), {"post_id": str(post_id), "url": url, "shot": str(path) if shot else None, "archive_url": archive_url,
              "att": 0 if wb.paused and not archive_url else 1})   # nicht versucht = kein Versuch verbraucht
        db.commit()                                  # je Beitrag: ein Abbruch verliert nichts
        archived += 1
        if not wb.paused:
            time.sleep(WAYBACK_PAUSE)
    logger.info("Archiviert: %d neue Beitraege (%d ohne archive.org-Link)", archived,
                0 if not archived else db.execute(text(
                    "SELECT count(*) FROM post_archives WHERE archive_org_url IS NULL "
                    "AND archived_at >= NOW() - INTERVAL '1 hour'")).scalar() or 0)
    return archived


def retry_wayback(db: Session, limit: int = 40, budget: Budget = NO_LIMIT, wb: "Wayback" = None) -> int:
    """Gescheiterte archive.org-Einreichungen erneut versuchen (aelteste Versuche zuerst)."""
    rows = db.execute(text(f"""
        SELECT pa.id, pa.original_url
        FROM post_archives pa
        WHERE pa.archive_org_url IS NULL
          AND pa.original_url IS NOT NULL
          AND pa.is_deleted = false
          AND pa.wayback_attempts < :max
          AND (pa.wayback_tried_at IS NULL OR pa.wayback_tried_at < NOW() - INTERVAL '{RETRY_AFTER}')
        ORDER BY pa.wayback_tried_at ASC NULLS FIRST
        LIMIT :limit
    """), {"max": WAYBACK_MAX_ATTEMPTS, "limit": limit}).fetchall()
    wb = wb or Wayback()
    if wb.paused:
        logger.info("archive.org gebremst -- erneute Versuche im naechsten Lauf")
        return 0
    ok = 0
    for archive_id, url in rows:
        if not budget.left() or wb.paused:
            break
        found = wb.submit(url)
        db.execute(text("""
            UPDATE post_archives
            SET archive_org_url = :u, wayback_attempts = wayback_attempts + 1, wayback_tried_at = NOW()
            WHERE id = :id
        """), {"u": found, "id": str(archive_id)})
        db.commit()
        ok += bool(found)
        time.sleep(WAYBACK_PAUSE)
    logger.info("archive.org erneut: %d von %d jetzt archiviert", ok, len(rows))
    return ok


def check_deleted_posts(db: Session, limit: int = 100, budget: Budget = NO_LIMIT) -> int:
    """Loeschpruefung reihum: am laengsten nicht gepruefte zuerst, mindestens 1 Tag nach Archivierung."""
    rows = db.execute(text("""
        SELECT pa.id, pa.original_url
        FROM post_archives pa
        WHERE pa.is_deleted = false
          AND pa.original_url IS NOT NULL
          AND pa.archived_at < NOW() - INTERVAL '1 day'
        ORDER BY pa.checked_at ASC NULLS FIRST, pa.archived_at ASC
        LIMIT :limit
    """), {"limit": limit}).fetchall()
    counts = {DELETED: 0, ALIVE: 0, UNKNOWN: 0}
    for archive_id, url in rows:
        if not budget.left():
            break
        state = _check(url)
        counts[state] += 1
        if state == DELETED:
            db.execute(text("""UPDATE post_archives SET is_deleted = true, deletion_detected_at = NOW(),
                               checked_at = NOW() WHERE id = :id"""), {"id": str(archive_id)})
            logger.info("Geloescht erkannt: %s", url)
        else:
            db.execute(text("UPDATE post_archives SET checked_at = NOW() WHERE id = :id"), {"id": str(archive_id)})
        db.commit()
        time.sleep(1.0 if platform(url) == "telegram" else 0.5)
    logger.info("Loeschpruefung: %d geloescht, %d vorhanden, %d unklar", counts[DELETED], counts[ALIVE], counts[UNKNOWN])
    return counts[DELETED]

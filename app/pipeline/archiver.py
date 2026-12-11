"""Archiv-Pipeline: Screenshots, Wayback Machine (archive.org) und Loeschungserkennung.

Je Lauf (Job archiver, stuendlich, scripts/run_archiver.py; nur Quellen aus ARCHIVE_SOURCES):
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


def _nitter_hosts() -> set:
    hosts = set()                        # eigene Instanz nur ueber die .env, nie im Code (oeffentliches Repo)
    base = os.getenv("NITTER_BASE_URL", "")
    if base:
        hosts.add((urlparse(base).hostname or "").lower())
    for var in ("NITTER_HOSTS", "NITTER_LINK_HOSTS"):   # NITTER_LINK_HOSTS: dieselbe Einstellung wie in app/config.py
        hosts |= {h.strip().lower() for h in os.getenv(var, "").split(",") if h.strip()}
    return hosts - {""}


def public_url(url: str) -> str:
    """Oeffentliche Original-URL fuer archive.org: Nitter-Links (eigene Instanz) -> x.com, ohne #-Anker.
    Die eigene Nitter-Instanz soll nicht bei archive.org landen; belegt werden soll der Beitrag auf X."""
    u = (url or "").split("#", 1)[0]
    parsed = urlparse(u)
    host = (parsed.hostname or "").lower()
    if host in _nitter_hosts() or host == "nitter" or host.startswith("nitter."):
        m = re.match(r"^/([A-Za-z0-9_]{1,15})/status/(\d+)", parsed.path)
        if m:
            return f"https://x.com/{m.group(1)}/status/{m.group(2)}"
        m = re.match(r"^/([A-Za-z0-9_]{1,15})/?$", parsed.path)
        if m:
            return f"https://x.com/{m.group(1)}"
    return u


JOB = "job:"                         # Kennzeichen: archive.org hat einen Auftrag angenommen, noch kein Schnappschuss
SKIP_HOSTS = {"news.google.com"}    # Weiterleitungs-Links ohne eigenen Inhalt: nichts zu belegen


def split_result(result: Optional[str]):
    """Ergebnis von Wayback.submit -> (archive_org_url, wayback_job)."""
    if result and result.startswith(JOB):
        return None, result[len(JOB):][:64]
    return result, None


def snapshot_url(status: dict) -> Optional[str]:
    """Antwort von /save/status/<job> -> fester Link auf den Schnappschuss, wenn fertig."""
    if status.get("status") == "success" and status.get("timestamp"):
        return f"https://web.archive.org/web/{status['timestamp']}/{status.get('original_url') or ''}"
    return None


def archivable(url: str) -> bool:
    """Lohnt eine Einreichung bei archive.org? Google-News-Weiterleitungen nicht."""
    host = (urlparse(url or "").hostname or "").lower()
    return bool(host) and host not in SKIP_HOSTS


def screenshot_url(url: str) -> str:
    """Nitter-Seiten ueber den Nitter-Dienst im Docker-Netz laden (NITTER_INTERNAL_URL, Standard http://nitter:8080),
    nicht ueber die oeffentliche Adresse: der Umweg ueber Cloudflare zurueck auf denselben Server laeuft oft in Timeouts."""
    u = (url or "").split("#", 1)[0]
    parsed = urlparse(u)
    host = (parsed.hostname or "").lower()
    internal = os.getenv("NITTER_INTERNAL_URL", "http://nitter:8080").rstrip("/")
    if internal and host in _nitter_hosts():
        return internal + parsed.path + (f"?{parsed.query}" if parsed.query else "")
    return u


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
            page.goto(url, wait_until="domcontentloaded", timeout=TIMEOUT_PAGE * 1000)
            try:                                 # Videos/Streams halten das Netz offen: kurz warten, nicht ewig
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass
            page.screenshot(path=str(out_path), full_page=True)
            browser.close()
        return True
    except Exception as e:
        logger.warning("Screenshot fehlgeschlagen %s: %s", url, e)
        return False


MIN_INTERVAL = float(os.getenv("ARCHIVE_ORG_MIN_INTERVAL", "8"))   # Sekunden zwischen ZWEI BELIEBIGEN Anfragen
_last_request = 0.0


def _throttle() -> None:
    """archive.org sperrt die IP (Connection refused), wenn mehr als etwa 15 Anfragen je Minute kommen.
    Alle Anfragen (Einreichen, Status, Auftraege) laufen deshalb hier durch: hoechstens eine je MIN_INTERVAL."""
    global _last_request
    wait = _last_request + MIN_INTERVAL - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_request = time.monotonic()


DOC_EXT = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".odt", ".zip", ".mp3", ".mp4", ".jpg", ".jpeg", ".png")


def is_document(url: str) -> bool:
    """Datei statt Webseite: kein Screenshot (der Browser wuerde nur einen Download starten)."""
    return urlparse(url or "").path.lower().endswith(DOC_EXT)


def archive_sources() -> list:
    """Quellen, deren Beitraege archiviert werden (Screenshot + archive.org). Presse, Bundestag, Landtage und
    Spenden-Meldungen nicht: deren Seiten bleiben dauerhaft abrufbar oder werden anderweitig archiviert."""
    raw = os.getenv("ARCHIVE_SOURCES", "telegram,rss,tiktok,youtube,x,twitter")
    return [x.strip() for x in raw.split(",") if x.strip()]


def _has_keys() -> bool:
    return bool(os.getenv("ARCHIVE_ORG_ACCESS_KEY") and os.getenv("ARCHIVE_ORG_SECRET"))


def wait_for_slot(max_wait: int = 180, get=None) -> bool:
    """Mit Schluessel: warten, bis archive.org einen freien Platz meldet (status/user -> available > 0).
    archive.org arbeitet nur wenige Auftraege eines Kontos gleichzeitig ab; wer darueber einreicht, bekommt 429."""
    if not _has_keys():
        return True
    get = get or (lambda: (_throttle(), httpx.get("https://web.archive.org/save/status/user", headers=_wayback_headers(),
                                    timeout=20).json())[1])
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
        time.sleep(30)
        waited += 30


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
        found, status = _submit_to_wayback(public_url(url))
        if isinstance(status, str) and status.startswith("blocked"):
            self.paused = True
            logger.warning("archive.org nimmt keine Verbindung an (%s) -- keine Einreichungen mehr in diesem Lauf",
                           status.split(":", 1)[1].strip() or "ohne Angabe")
            return None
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
                if status == 429 and _has_keys():
                    # alle Plaetze des Kontos belegt: erst nachfragen, wenn archive.org es meldet (spart Anfragen)
                    logger.info("Wayback Machine: alle Plaetze belegt, warte auf einen freien")
                    if not wait_for_slot():
                        return None, status
                else:
                    wait = 15 * attempt
                    logger.info("Wayback Machine: HTTP %s, warte %ds (Versuch %d)", status or "-", wait, attempt + 1)
                    time.sleep(wait)
            _throttle()
            r = httpx.post("https://web.archive.org/save", data={"url": url, "capture_all": "on"},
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
                    return f"{JOB}{job}", status
            return None, status
        except httpx.ConnectError as e:
            return None, f"blocked: {e}"     # Verbindung abgewiesen: nicht weiter anklopfen
        except Exception as e:
            status = None
            logger.info("Wayback Machine: %s bei %s", type(e).__name__, url)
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
    """Beitraege ohne Archiv: Screenshot und archive.org. Neueste zuerst.
    Dieselbe URL (z. B. eine Drucksache, auf die mehrere Beitraege zeigen) wird nur einmal eingereicht."""
    rows = db.execute(text("""
        SELECT p.id, p.url, p.published_at
        FROM posts p
        LEFT JOIN post_archives pa ON pa.post_id = p.id
        WHERE p.url IS NOT NULL
          AND p.is_filtered_out = false
          AND pa.id IS NULL
          AND p.source = ANY(:sources)
          AND p.published_at >= NOW() - INTERVAL '30 days'
        ORDER BY p.published_at DESC
        LIMIT :limit
    """), {"limit": limit, "sources": archive_sources()}).fetchall()

    wb = wb or Wayback()
    archived = reused = 0
    seen = {}                                      # URL -> Ergebnis in diesem Lauf
    for post_id, url, pub_date in rows:
        if not budget.left():
            logger.info("Zeitbudget erreicht, Rest im naechsten Lauf")
            break
        if url in seen:
            shot_path, archive_url, job, att = seen[url]
            reused += 1
            db.execute(text("""
                INSERT INTO post_archives
                  (post_id, original_url, screenshot_path, archive_org_url, is_deleted, archived_at,
                   wayback_attempts, wayback_tried_at, wayback_job)
                VALUES (:post_id, :url, :shot, :archive_url, false, NOW(), :att, NOW(), :job)
                ON CONFLICT DO NOTHING
            """), {"post_id": str(post_id), "url": url, "shot": shot_path, "archive_url": archive_url,
                  "att": att, "job": job})
            db.commit()
            archived += 1
            continue
        prev = db.execute(text("""
            SELECT screenshot_path, archive_org_url, wayback_job FROM post_archives
            WHERE original_url = :url AND (archive_org_url IS NOT NULL OR wayback_job IS NOT NULL
                                           OR screenshot_path IS NOT NULL)
            ORDER BY archived_at DESC LIMIT 1
        """), {"url": url}).first()
        if prev:                                   # schon archiviert: Ergebnis uebernehmen, nichts neu anfragen
            shot_path, archive_url, job, att = prev[0], prev[1], prev[2], 1
            reused += 1
        else:
            pub_date = pub_date or datetime.now(timezone.utc)
            path = None if is_document(url) else _screenshot_path(str(post_id), pub_date)
            shot_path = str(path) if path and _take_screenshot(screenshot_url(url), path) else None
            skip = not archivable(url)
            archive_url, job = split_result(None if skip else wb.submit(url))
            att = WAYBACK_MAX_ATTEMPTS if skip else (0 if wb.paused and not (archive_url or job) else 1)
        db.execute(text("""
            INSERT INTO post_archives
              (post_id, original_url, screenshot_path, archive_org_url, is_deleted, archived_at,
               wayback_attempts, wayback_tried_at, wayback_job)
            VALUES (:post_id, :url, :shot, :archive_url, false, NOW(), :att, NOW(), :job)
            ON CONFLICT DO NOTHING
        """), {"post_id": str(post_id), "url": url, "shot": shot_path, "archive_url": archive_url,
              "att": att, "job": job})               # att 0 = nicht versucht, kein Versuch verbraucht
        db.commit()                                  # je Beitrag: ein Abbruch verliert nichts
        seen[url] = (shot_path, archive_url, job, att)
        archived += 1
    logger.info("Archiviert: %d neue Beitraege, davon %d mit schon archivierter URL", archived, reused)
    return archived


def retry_wayback(db: Session, limit: int = 150, budget: Budget = NO_LIMIT, wb: "Wayback" = None) -> int:
    """Gescheiterte archive.org-Einreichungen erneut versuchen (aelteste Versuche zuerst), nur Quellen aus ARCHIVE_SOURCES."""
    rows = db.execute(text(f"""
        SELECT pa.id, pa.original_url
        FROM post_archives pa
        JOIN posts p ON p.id = pa.post_id AND p.source = ANY(:sources)
        WHERE pa.archive_org_url IS NULL
          AND pa.original_url IS NOT NULL
          AND pa.is_deleted = false
          AND pa.wayback_attempts < :max
          AND pa.wayback_job IS NULL
          AND pa.original_url NOT LIKE :skip
          AND (pa.wayback_tried_at IS NULL OR pa.wayback_tried_at < NOW() - INTERVAL '{RETRY_AFTER}')
        ORDER BY pa.wayback_tried_at ASC NULLS FIRST
        LIMIT :limit
    """), {"max": WAYBACK_MAX_ATTEMPTS, "limit": limit, "skip": "https://news.google.com/%",
          "sources": archive_sources()}).fetchall()
    wb = wb or Wayback()
    if wb.paused:
        logger.info("archive.org gebremst -- erneute Versuche im naechsten Lauf")
        return 0
    ok = 0
    for archive_id, url in rows:
        if not budget.left() or wb.paused:
            break
        found, job = split_result(wb.submit(url))
        db.execute(text("""
            UPDATE post_archives
            SET archive_org_url = :u, wayback_job = :job, wayback_attempts = wayback_attempts + 1,
                wayback_tried_at = NOW()
            WHERE id = :id
        """), {"u": found, "job": job, "id": str(archive_id)})
        db.commit()
        ok += bool(found or job)
    logger.info("archive.org erneut: %d von %d jetzt archiviert", ok, len(rows))
    return ok


def resolve_jobs(db: Session, limit: int = 200, budget: Budget = NO_LIMIT, get=None) -> int:
    """Auftraege bei archive.org abholen: fertig -> fester Link; Fehler -> spaeter neu einreichen."""
    rows = db.execute(text("""
        SELECT id, wayback_job, original_url, wayback_tried_at < NOW() - INTERVAL '3 hours' AS old
        FROM post_archives WHERE wayback_job IS NOT NULL
        ORDER BY wayback_tried_at ASC LIMIT :limit
    """), {"limit": limit}).fetchall()
    get = get or (lambda job: (_throttle(), httpx.get(f"https://web.archive.org/save/status/{job}",
                                                      headers=_wayback_headers(), timeout=20).json())[1])
    done = failed = 0
    for archive_id, job, url, old in rows:
        if not budget.left():
            break
        try:
            st = get(job)
        except Exception as e:
            logger.info("archive.org Status %s nicht lesbar: %s", job, type(e).__name__)
            break                                    # archive.org gerade nicht erreichbar: spaeter weiter
        snap = snapshot_url(st)
        if snap:
            db.execute(text("UPDATE post_archives SET archive_org_url = :u, wayback_job = NULL WHERE id = :id"),
                       {"u": snap, "id": str(archive_id)})
            done += 1
        elif st.get("status") == "error" or old:
            logger.info("archive.org: %s fuer %s (%s)", st.get("status_ext") or st.get("status") or "zu alt", url,
                        (st.get("message") or "")[:120])
            db.execute(text("UPDATE post_archives SET wayback_job = NULL WHERE id = :id"), {"id": str(archive_id)})
            failed += 1
        db.commit()
    logger.info("archive.org Auftraege: %d fertig, %d gescheitert (werden neu versucht), %d offen",
                done, failed, len(rows) - done - failed)
    return done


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

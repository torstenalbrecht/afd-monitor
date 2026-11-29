"""Täglicher Social-Media-Post auf Mastodon und Bluesky.

Standard: das freigegebene Presseschau-Video (/admin/video), sobald es fertig gerendert ist. Der Job läuft dafür
alle 15 Minuten (deploy/jobs.conf); gepostet wird je Tag und Plattform genau einmal (app/video/social.py).
Ist bis SOCIAL_TEXT_FALLBACK_HOUR (Standard 21 Uhr) kein Video fertig, kommt wie früher der Text mit Screenshot.
SOCIAL_VIDEO=false stellt auf den alten Ablauf zurück (nur Text).

KI-Kennzeichnung gemäß EU AI Act Art. 50 in jedem Post. Screenshot-Fehler blockieren den Text-Post NICHT.

    python3 scripts/run_social_post.py            # normaler Lauf
    python3 scripts/run_social_post.py --status   # nur anzeigen, was passieren würde
"""
import logging, sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select
from app.db import SessionLocal
from app.models import DailySummary
from app.config import get_settings
from app.video import social

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

MASTODON_MAX = 480
BLUESKY_MAX  = 295
HASHTAGS     = "#AfD, #Antifa, #Zivilgesellschaft, #OSINT"
KI_LABEL     = "🤖 KI-generiert (Anthropic Claude) gemäß EU AI Act Art. 50"


def build_text(summary: DailySummary, max_len: int) -> str:
    t      = summary.summary_date
    header = (
        f"AfD-Monitor {date.today().strftime('%d.%m.%Y')}\n\n"
        f"Presseschau: AfD und ihr Umfeld "
        f"({(t - timedelta(days=1)).strftime('%-d.')}–"
        f"{t.strftime('%-d. %B %Y')})\n\n"
    )
    footer   = f"\n\n{KI_LABEL}\n{HASHTAGS}\nhttps://afd-monitor.de"
    body_max = max_len - len(header) - len(footer) - 3
    body     = (summary.summary_text[:body_max] + "…"
                if len(summary.summary_text) > body_max
                else summary.summary_text)
    return header + body + footer


def take_screenshot(url: str, path: str) -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
            page = browser.new_page(viewport={"width": 1200, "height": 630})
            page.goto(url, wait_until="networkidle", timeout=20000)
            page.screenshot(path=path, full_page=False)
            browser.close()
        return True
    except Exception as e:
        logger.warning("Screenshot fehlgeschlagen (ignoriert): %s", e)
        return False


def post_mastodon(text: str, image_path, settings) -> bool:
    if not settings.mastodon_api_base_url or not settings.mastodon_access_token:
        logger.info("Mastodon nicht konfiguriert")
        return False
    try:
        from mastodon import Mastodon
        m = Mastodon(api_base_url=settings.mastodon_api_base_url,
                     access_token=settings.mastodon_access_token)
        media_id = None
        if image_path and Path(image_path).exists():
            media    = m.media_post(image_path, mime_type="image/png",
                                    description="AfD-Monitor Tageszusammenfassung (KI-generiert)")
            media_id = media["id"]
        m.status_post(text[:MASTODON_MAX], media_ids=[media_id] if media_id else None)
        logger.info("Mastodon: gepostet (%d Z)", len(text))
        return True
    except Exception:
        logger.exception("Mastodon-Fehler")
        return False


def post_bluesky(text: str, image_path, settings) -> bool:
    if not settings.bluesky_handle or not settings.bluesky_app_password:
        logger.info("Bluesky nicht konfiguriert")
        return False
    try:
        import httpx
        resp = httpx.post(
            "https://bsky.social/xrpc/com.atproto.server.createSession",
            json={"identifier": settings.bluesky_handle,
                  "password":   settings.bluesky_app_password},
        )
        resp.raise_for_status()
        session = resp.json()
        token, did = session["accessJwt"], session["did"]
        text = text[:BLUESKY_MAX]
        record: dict = {
            "$type": "app.bsky.feed.post",
            "text":  text,
            "facets": social.facets(text),          # Link und Hashtags klickbar
            "createdAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "langs": ["de"],
        }
        if image_path and Path(image_path).exists():
            with open(image_path, "rb") as f:
                img = f.read()
            blob = httpx.post(
                "https://bsky.social/xrpc/com.atproto.repo.uploadBlob",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "image/png"},
                content=img,
            )
            if blob.status_code == 200:
                record["embed"] = {"$type": "app.bsky.embed.images",
                                   "images": [{"image": blob.json()["blob"],
                                               "alt": "AfD-Monitor (KI-generiert)"}]}
        httpx.post(
            "https://bsky.social/xrpc/com.atproto.repo.createRecord",
            headers={"Authorization": f"Bearer {token}"},
            json={"repo": did, "collection": "app.bsky.feed.post", "record": record},
        ).raise_for_status()
        logger.info("Bluesky: gepostet (%d Z)", len(text))
        return True
    except Exception:
        logger.exception("Bluesky-Fehler")
        return False


def post_text(db, settings, day: date, state: dict) -> None:
    """Alter Ablauf: Zusammenfassung als Text mit Screenshot, je offene Plattform einmal."""
    summary = db.scalars(
        select(DailySummary)
        .where(DailySummary.summary_date == day)
        .where(DailySummary.bundesland.is_(None))
    ).first()
    if not summary:
        logger.warning("Keine Bund-Zusammenfassung für %s", day)
        return
    screenshot = "/tmp/afd-monitor-screenshot.png"
    ok = take_screenshot("http://localhost:8000/", screenshot)
    if not ok:
        ok = take_screenshot(settings.dashboard_public_url or "https://afd-monitor.de", screenshot)
    if not ok:
        screenshot = None
    on = social.configured(settings)
    for p, fn, maxlen in (("mastodon", post_mastodon, MASTODON_MAX), ("bluesky", post_bluesky, BLUESKY_MAX)):
        if p in state or not on[p]:
            continue
        text = build_text(summary, maxlen)
        logger.info("%s (%d Z): %s", p, len(text), text[:80])
        if fn(text, screenshot, settings):
            state[p] = {"art": "text", "zeit": datetime.now(timezone.utc).isoformat()}
            social.save_state(db, day, state)


def main() -> None:
    settings = get_settings()
    only_status = "--status" in sys.argv
    day = social.presseschau_day()
    db = SessionLocal()
    try:
        state = social.load_state(db, day)
        on = [p for p, ok in social.configured(settings).items() if ok]
        draft, path = social.ready_video(db, day) if social.video_enabled() else (None, None)
        what = social.decide(state, bool(path), social.now_hour(), social.fallback_hour(),
                             social.video_enabled(), on)
        info = draft.status if draft else "kein Entwurf"
        logger.info("Presseschau %s: %s (Video: %s, erledigt: %s)", day, what, info, ", ".join(state) or "nichts")
        if only_status or what in ("done", "wait"):
            return
        if what == "video":
            social.post_videos(db, settings, day, draft, path, state)
        else:
            post_text(db, settings, day, state)
        if not any(p in state for p in on):
            logger.warning("Kein Post gesendet — Credentials prüfen")
    finally:
        db.close()


if __name__ == "__main__":
    main()

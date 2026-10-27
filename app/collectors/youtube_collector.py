"""YouTube Data API v3 Collector.

Sammelt Videos von konfigurierten YouTube-Kanaelen.
API-Key aus YOUTUBE_API_KEY in .env.

Channel-IDs: Die YouTube API erwartet IDs im Format UCxxxxxxxxxx.
@Handles werden automatisch aufgeloest.
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.llm_batch import submit_and_wait
from app.models import YoutubeChannel, YoutubeVideo

logger = logging.getLogger(__name__)

YT_API_BASE = "https://www.googleapis.com/youtube/v3"
REQUEST_TIMEOUT = 15

SUMMARY_SYSTEM = """\
Fasse dieses YouTube-Video in 2-3 Saetzen zusammen fuer ein AfD-Monitoring-Dashboard.
Sachlich, distanziert, auf Deutsch. Nur Titel und Beschreibung als Grundlage."""


def resolve_channel_id(api_key: str, handle_or_id: str) -> Optional[str]:
    """Loest @Handle oder Kanal-URL zur echten UCxxxxxxxxxx Channel-ID auf."""
    handle = handle_or_id.strip().lstrip("@")

    # Bereits eine Channel-ID?
    if handle.startswith("UC") and len(handle) >= 20:
        return handle

    # @Handle -> Channel-ID via forHandle
    with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
        resp = client.get(f"{YT_API_BASE}/channels", params={
            "key": api_key,
            "forHandle": handle,
            "part": "id",
        })
        if resp.status_code == 200:
            items = resp.json().get("items", [])
            if items:
                return items[0]["id"]

        # Fallback: forUsername
        resp2 = client.get(f"{YT_API_BASE}/channels", params={
            "key": api_key,
            "forUsername": handle,
            "part": "id",
        })
        if resp2.status_code == 200:
            items = resp2.json().get("items", [])
            if items:
                return items[0]["id"]

    logger.warning("Channel-ID nicht gefunden fuer: %s", handle_or_id)
    return None


def collect_all_channels(db: Session, lookback_hours: int = 26) -> int:
    settings = get_settings()
    api_key = getattr(settings, "youtube_api_key", "")
    if not api_key:
        logger.info("YOUTUBE_API_KEY nicht konfiguriert -- YouTube-Collector inaktiv.")
        return 0

    channels = list(db.scalars(
        select(YoutubeChannel).where(YoutubeChannel.active.is_(True))
    ))
    if not channels:
        logger.info("Keine YouTube-Kanaele konfiguriert.")
        return 0

    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    total = 0

    for channel in channels:
        try:
            # Handle zu Channel-ID aufloesen falls noetig
            real_id = resolve_channel_id(api_key, channel.channel_id)
            if not real_id:
                logger.warning("Ueberspringe Kanal %s -- keine Channel-ID", channel.channel_id)
                continue

            # Channel-ID in DB aktualisieren falls noetig
            if real_id != channel.channel_id:
                logger.info("Channel-ID aktualisiert: %s -> %s", channel.channel_id, real_id)
                channel.channel_id = real_id
                db.commit()

            videos = _fetch_recent_videos(api_key, real_id, cutoff)
            new_videos = _save_new_videos(db, channel, videos)
            total += new_videos
            logger.info("YouTube: %s -> %d neue Videos", channel.channel_name, new_videos)
        except Exception:
            logger.exception("YouTube-Fehler fuer Kanal %s", channel.channel_id)

    _summarize_pending(db)
    return total


def _fetch_recent_videos(api_key: str, channel_id: str, cutoff: datetime) -> list:
    published_after = cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
    with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
        search_resp = client.get(f"{YT_API_BASE}/search", params={
            "key": api_key,
            "channelId": channel_id,
            "part": "id",
            "type": "video",
            "publishedAfter": published_after,
            "maxResults": 20,
            "order": "date",
        })
        search_resp.raise_for_status()
        video_ids = [
            item["id"]["videoId"]
            for item in search_resp.json().get("items", [])
            if item.get("id", {}).get("videoId")
        ]
        if not video_ids:
            return []

        details_resp = client.get(f"{YT_API_BASE}/videos", params={
            "key": api_key,
            "id": ",".join(video_ids),
            "part": "snippet,statistics,contentDetails",
        })
        details_resp.raise_for_status()
        return details_resp.json().get("items", [])


def _parse_duration(iso_duration: str) -> Optional[int]:
    import re
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso_duration or "")
    if not m:
        return None
    h, mn, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mn * 60 + s


def _save_new_videos(db: Session, channel: YoutubeChannel, items: list) -> int:
    saved = 0
    for item in items:
        video_id = item["id"]
        if db.scalars(select(YoutubeVideo).where(YoutubeVideo.video_id == video_id)).first():
            continue
        snippet = item.get("snippet", {})
        stats = item.get("statistics", {})
        content = item.get("contentDetails", {})
        published_str = snippet.get("publishedAt")
        published_at = None
        if published_str:
            try:
                published_at = datetime.fromisoformat(published_str.replace("Z", "+00:00"))
            except ValueError:
                pass
        db.add(YoutubeVideo(
            video_id=video_id,
            channel_id=channel.channel_id,
            channel_name=channel.channel_name,
            person_id=channel.person_id,
            title=snippet.get("title", "")[:512],
            description=snippet.get("description", "")[:5000],
            published_at=published_at,
            view_count=int(stats.get("viewCount", 0)) or None,
            like_count=int(stats.get("likeCount", 0)) or None,
            comment_count=int(stats.get("commentCount", 0)) or None,
            duration_seconds=_parse_duration(content.get("duration")),
            thumbnail_url=(
                snippet.get("thumbnails", {}).get("high", {}).get("url") or
                snippet.get("thumbnails", {}).get("default", {}).get("url")
            ),
        ))
        saved += 1
    if saved:
        db.commit()
    return saved


def _summarize_pending(db: Session, limit: int = 20) -> None:
    pending = list(db.scalars(
        select(YoutubeVideo)
        .where(YoutubeVideo.llm_summary.is_(None))
        .order_by(YoutubeVideo.collected_at.desc())
        .limit(limit)
    ))
    if not pending:
        return
    batch = [
        {
            "custom_id": f"yt-{i}",
            "model_key": "triage",
            "max_tokens": 200,
            "system": SUMMARY_SYSTEM,
            "messages": [{"role": "user", "content": f"Titel: {v.title}\n\nBeschreibung:\n{(v.description or '')[:2000]}"}],
        }
        for i, v in enumerate(pending)
    ]
    results = submit_and_wait(batch)
    for i, video in enumerate(pending):
        video.llm_summary = results.get(f"yt-{i}")
    db.commit()
    logger.info("YouTube: %d Zusammenfassungen erstellt", len(pending))


# Compat-Alias fuer Tests und externe Aufrufe
def collect_youtube(db, lookback_hours: int = 26) -> int:
    """Convenience-Wrapper um collect_all_channels()."""
    return collect_all_channels(db, lookback_hours=lookback_hours)

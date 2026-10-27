"""TikTok Research API Collector.

Nutzt die offizielle TikTok Research API (nicht Scraping).
Zugang: https://developers.tiktok.com/products/research-api
Voraussetzung: qualifizierter akademischer oder journalistischer Account,
               Antragsprozess bei TikTok erforderlich.

Ohne TIKTOK_CLIENT_KEY/SECRET in .env bleibt der Collector inaktiv.

Wichtig: Die Research API erlaubt nur Daten der letzten 30 Tage und hat
strikte Rate-Limits (1000 Requests/Tag). Wir suchen nach Videos, die
"AfD" oder verwandte Begriffe im Keyword-Feld haben (Titel, Beschreibung,
Hashtags). Video-URLs werden als Quelle gespeichert -- kein Download,
kein Speichern von Videodaten.
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from app.collectors.base import BaseCollector, RawItem
from app.config import get_settings
from app.regions import bundesland_for_tiktok_account

logger = logging.getLogger(__name__)

TIKTOK_AUTH_URL = "https://open.tiktokapis.com/v2/oauth/token/"
TIKTOK_VIDEO_SEARCH_URL = "https://open.tiktokapis.com/v2/research/video/query/"

SEARCH_KEYWORDS = ["AfD", "Alternative fuer Deutschland", "Weidel", "Hoecke"]


class TikTokCollector(BaseCollector):
    source_name = "tiktok"

    def __init__(self, lookback_days: int = 2):
        self.settings = get_settings()
        self.lookback_days = lookback_days
        self._token: Optional[str] = None

    def collect(self) -> list:
        if not self.settings.tiktok_client_key or not self.settings.tiktok_client_secret:
            logger.info("TikTok-Zugangsdaten fehlen -- Collector inaktiv.")
            return []

        try:
            self._token = self._get_access_token()
        except Exception:
            logger.exception("TikTok-Authentifizierung fehlgeschlagen")
            return []

        end_dt = datetime.now(timezone.utc)
        start_dt = end_dt - timedelta(days=self.lookback_days)

        items = []
        for keyword in SEARCH_KEYWORDS:
            try:
                items.extend(self._search_videos(keyword, start_dt, end_dt))
            except Exception:
                logger.exception("TikTok-Suche fuer '%s' fehlgeschlagen", keyword)

        # Deduplizieren nach video_id
        seen = set()
        unique = []
        for item in items:
            if item.source_id not in seen:
                seen.add(item.source_id)
                unique.append(item)

        logger.info("TikTok: %d neue Items gesammelt", len(unique))
        return unique

    def _get_access_token(self) -> str:
        with httpx.Client(timeout=30) as client:
            resp = client.post(TIKTOK_AUTH_URL, data={
                "client_key": self.settings.tiktok_client_key,
                "client_secret": self.settings.tiktok_client_secret,
                "grant_type": "client_credentials",
            })
            resp.raise_for_status()
            data = resp.json()
            if "access_token" not in data:
                raise ValueError(f"Kein access_token in Antwort: {data}")
            return data["access_token"]

    def _search_videos(self, keyword: str, start_dt: datetime, end_dt: datetime) -> list:
        headers = {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}
        payload = {
            "query": {
                "and": [{"operation": "IN", "field_name": "keyword", "field_values": [keyword]}]
            },
            "start_date": start_dt.strftime("%Y%m%d"),
            "end_date": end_dt.strftime("%Y%m%d"),
            "max_count": 100,
            "fields": "id,create_time,username,video_description,share_url,hashtag_names",
        }
        with httpx.Client(timeout=30) as client:
            resp = client.post(TIKTOK_VIDEO_SEARCH_URL, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()

        items = []
        for video in data.get("data", {}).get("videos", []):
            video_id = str(video.get("id", ""))
            username = video.get("username", "")
            description = video.get("video_description", "")
            hashtags = " ".join(f"#{h}" for h in video.get("hashtag_names", []))
            text = f"{description} {hashtags}".strip()
            if not text:
                continue

            create_time = video.get("create_time")
            if create_time:
                published = datetime.fromtimestamp(create_time, tz=timezone.utc)
            else:
                published = datetime.now(timezone.utc)

            account_key = f"@{username}"
            items.append(RawItem(
                source=self.source_name,
                source_id=video_id,
                channel_or_account=account_key,
                author_display_name=username,
                text=text,
                url=video.get("share_url"),
                published_at=published,
                bundesland=bundesland_for_tiktok_account(account_key),
            ))
        return items

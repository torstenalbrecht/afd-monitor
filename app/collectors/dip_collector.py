import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from app.collectors.base import BaseCollector, RawItem
from app.config import get_settings

logger = logging.getLogger(__name__)
DIP_BASE_URL = "https://search.dip.bundestag.de/api/v1"


class DIPCollector(BaseCollector):
    source_name = "bundestag_dip"

    def __init__(self, lookback_days: Optional[int] = None):
        self.settings = get_settings()
        self.lookback_days = lookback_days or self.settings.dip_lookback_days

    def collect(self) -> list:
        if not self.settings.dip_api_key:
            logger.warning("DIP_API_KEY fehlt.")
            return []
        start = (datetime.now(timezone.utc) - timedelta(days=self.lookback_days)).date()
        items = []
        try:
            with httpx.Client(timeout=30) as client:
                resp = client.get(f"{DIP_BASE_URL}/aktivitaet", params={
                    "apikey": self.settings.dip_api_key,
                    "f.datum.start": start.isoformat(), "format": "json",
                })
                resp.raise_for_status()
                for entry in resp.json().get("documents", []):
                    item = self._parse_entry(entry)
                    if item:
                        items.append(item)
        except Exception:
            logger.exception("DIP-Abruf fehlgeschlagen")
        logger.info("DIP: %d Items", len(items))
        return items

    def _parse_entry(self, entry: dict) -> Optional[RawItem]:
        haystack = entry.get("titel", "") + " " + entry.get("vorgangstyp", "")
        if "afd" not in haystack.lower():
            return None
        fundstelle = entry.get("fundstelle", {})
        published = self._parse_date(fundstelle.get("datum") or entry.get("datum"))
        if not published:
            return None
        return RawItem(
            source=self.source_name, source_id=str(entry.get("id")),
            channel_or_account=f"Bundestag: {entry.get('aktivitaetsart', 'Aktivitaet')}",
            author_display_name=None, text=entry.get("titel", ""),
            url=fundstelle.get("pdf_url") or fundstelle.get("url"),
            published_at=published, bundesland=None,
        )

    @staticmethod
    def _parse_date(value: Optional[str]) -> Optional[datetime]:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
        except ValueError:
            return None

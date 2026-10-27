from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Optional


@dataclass
class RawItem:
    source: str
    source_id: str
    channel_or_account: str
    author_display_name: Optional[str]
    text: str
    url: Optional[str]
    published_at: datetime
    bundesland: Optional[str] = None
    category: Optional[str] = None   # None = normal, "umfeld" = Umfeld-Medium


class BaseCollector(ABC):
    source_name: str

    @abstractmethod
    def collect(self) -> list:
        ...

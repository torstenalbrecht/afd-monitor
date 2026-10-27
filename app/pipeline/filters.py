from app.collectors.base import RawItem
from app.config import get_settings


def matched_keywords(item) -> list:
    """Gibt gematchte Keywords zurueck. Akzeptiert RawItem oder String."""
    if isinstance(item, str):
        text_lower = item.lower()
    else:
        text_lower = (item.text or "").lower()
    return [kw for kw in get_settings().filter_keyword_list if kw in text_lower]


def is_relevant(item) -> bool:
    """Prueft Relevanz. Akzeptiert RawItem oder String."""
    return len(matched_keywords(item)) > 0

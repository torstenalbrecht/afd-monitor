"""Telegram-Kanalnamen pruefen und vereinheitlichen (ohne telethon-Abhaengigkeit)."""
import re

_USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_TME = re.compile(r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,31})/?(?:\?.*)?$")


def normalize_handle(handle: str):
    """'@Name', 't.me/Name', 'https://t.me/s/Name' -> 'Name'; alles andere -> None."""
    h = (handle or "").strip().lstrip("@")
    m = _TME.match(h)
    if m:
        return m.group(1)
    return h if _USERNAME.match(h) else None

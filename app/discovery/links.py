"""URL-Klassifikation und Link-Extraktion (rein funktional, ohne DB/Netz)."""
import re
from dataclasses import dataclass
from typing import Iterable, Optional
from urllib.parse import urljoin, urlparse

URL_RE = re.compile(r"https?://[^\s<>\"'\\)]+", re.IGNORECASE)
# Telegram-Links stehen in Posts oft ohne Schema ("t.me/kanal")
BARE_TME_RE = re.compile(r"(?<![\w/.@-])(?:t|telegram)\.me/[^\s<>\"'\\)]+", re.IGNORECASE)

# Pfade, die keine Profile sind
_TG_RESERVED = {"joinchat", "share", "s", "addstickers", "addlist", "proxy", "socks", "iv", "c", "login"}
_X_RESERVED = {"intent", "share", "home", "i", "hashtag", "search", "explore", "settings", "login"}
_FB_RESERVED = {"sharer", "sharer.php", "share", "share.php", "dialog", "plugins", "tr", "login", "policies", "help"}
_IG_RESERVED = {"p", "reel", "reels", "explore", "accounts", "stories", "direct"}


@dataclass(frozen=True)
class Found:
    url: str          # kanonische URL (Dedupe-Schluessel)
    kind: str         # telegram | youtube | rss | other
    reason: str
    platform: str = ""  # nur informativ: x, instagram, facebook, tiktok ...


def _segments(parsed) -> list:
    return [s for s in parsed.path.split("/") if s]


def classify_url(url: str) -> Optional[tuple]:
    """Gibt (kind, kanonische_url, platform) zurueck oder None."""
    try:
        p = urlparse(url.strip())
    except ValueError:
        return None
    host = (p.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    seg = _segments(p)

    if host in ("t.me", "telegram.me") and seg:
        h = seg[0]
        if h.lower() in _TG_RESERVED or h.startswith("+") or not re.fullmatch(r"\w{4,32}", h):
            return None
        return "telegram", f"https://t.me/{h}", "telegram"

    if host in ("youtube.com", "music.youtube.com") and seg:
        if seg[0].startswith("@"):
            return "youtube", f"https://www.youtube.com/{seg[0]}", "youtube"
        if seg[0] == "channel" and len(seg) > 1 and re.fullmatch(r"UC[\w-]{20,}", seg[1]):
            return "youtube", f"https://www.youtube.com/channel/{seg[1]}", "youtube"
        return None

    if host in ("x.com", "twitter.com") and seg:
        h = seg[0]
        if h.lower() in _X_RESERVED or not re.fullmatch(r"\w{1,15}", h):
            return None
        return "other", f"https://x.com/{h}", "x"

    if host == "instagram.com" and seg:
        h = seg[0]
        if h.lower() in _IG_RESERVED or not re.fullmatch(r"[\w.]{1,30}", h):
            return None
        return "other", f"https://www.instagram.com/{h}", "instagram"

    if host in ("facebook.com", "fb.com") and seg:
        h = seg[0]
        if h.lower() in _FB_RESERVED:
            return None
        if h.lower() == "profile.php":  # Privatprofil-Muster: ignorieren
            return None
        return "other", f"https://www.facebook.com/{h}", "facebook"

    if host == "tiktok.com" and seg and seg[0].startswith("@"):
        return "other", f"https://www.tiktok.com/{seg[0]}", "tiktok"

    return None


def urls_in_text(text: str) -> Iterable:
    text = text or ""
    for m in URL_RE.findall(text):
        yield m.rstrip(".,;:!?")
    for m in BARE_TME_RE.findall(text):
        yield "https://" + m.rstrip(".,;:!?")


def extract_found(html: str, base_url: str, reason: str) -> list:
    """Social-Links und RSS-Feeds aus einer HTML-Seite ziehen."""
    found: dict = {}
    for u in urls_in_text(html):
        c = classify_url(u)
        if c:
            kind, canon, platform = c
            found.setdefault(canon, Found(canon, kind, reason, platform))
    for feed in _rss_links(html, base_url):
        found.setdefault(feed, Found(feed, "rss", reason, "rss"))
    return list(found.values())


def _rss_links(html: str, base_url: str) -> list:
    try:
        import lxml.html
        doc = lxml.html.fromstring(html)
    except Exception:
        return []
    out = []
    for link in doc.xpath("//link[@rel='alternate']"):
        if (link.get("type") or "").lower() in ("application/rss+xml", "application/atom+xml") and link.get("href"):
            out.append(urljoin(base_url, link.get("href")))
    return out


SUBPAGE_HINT = re.compile(r"impressum|kontakt|kreisverband|ortsverband|verband|team|abgeordnete|ueber-uns|ueber|folgen|social", re.I)


def subpage_links(html: str, base_url: str, limit: int = 4) -> list:
    """Interne Unterseiten, auf denen Social-Links typischerweise stehen."""
    try:
        import lxml.html
        doc = lxml.html.fromstring(html)
    except Exception:
        return []
    host = urlparse(base_url).hostname
    seen, out = set(), []
    for a in doc.xpath("//a[@href]"):
        href = urljoin(base_url, a.get("href"))
        pu = urlparse(href)
        if pu.hostname != host or pu.scheme not in ("http", "https"):
            continue
        clean = pu._replace(fragment="", query="").geturl()
        if clean in seen or clean.rstrip("/") == base_url.rstrip("/"):
            continue
        if SUBPAGE_HINT.search(pu.path) or SUBPAGE_HINT.search(a.text_content() or ""):
            seen.add(clean)
            out.append(clean)
            if len(out) >= limit:
                break
    return out

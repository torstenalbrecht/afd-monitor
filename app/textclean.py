"""Feed-Texte mit eingebettetem HTML (z. B. Landtags-Feeds: <br />, <a href=...>PDF</a>) fuer Anzeige und Auswertung bereinigen.

Nur Darstellung: gespeicherte Texte (und damit Dedupe-Hashes) bleiben unveraendert.
"""
import re
from html import unescape

_BR = re.compile(r"<\s*br\s*/?\s*>|</\s*(p|div|li|tr)\s*>", re.I)
_A = re.compile(r"<a\b[^>]*?href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a\s*>", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"[ \t ]+")
_NL = re.compile(r"\s*\n\s*(\n\s*)*")


def has_html(s: str | None) -> bool:
    return bool(s) and ("<" in s and ">" in s)


def html_to_text(s: str | None) -> str:
    """Tags raus, <br> -> Zeilenumbruch, Entities aufloesen. Reiner Text bleibt unveraendert."""
    if not s:
        return ""
    if not has_html(s) and "&" not in s:
        return s
    t = _BR.sub("\n", s)
    t = _A.sub(lambda m: m.group(2), t)          # Linktext behalten, Ziel steht in links()
    t = _TAG.sub("", t)
    t = unescape(t)
    t = _SPACE.sub(" ", t)
    t = _NL.sub("\n", t)
    return t.strip()


def links(s: str | None) -> list:
    """[(Text, URL)] der http(s)-Links im Rohtext (nur zur Anzeige als echte Links)."""
    out = []
    for href, label in _A.findall(s or ""):
        href = unescape(href).strip()
        if href.startswith(("http://", "https://")):
            out.append((html_to_text(label) or "Link", href))
    return out


def safe_headline(h: str | None) -> str:
    """ts_headline-Ausgabe: nur die <b>-Hervorhebung bleibt, alles andere (auch fremdes HTML aus Feeds) wird entschaerft."""
    from markupsafe import Markup, escape
    t = (h or "").replace("<b>", "\ue000").replace("</b>", "\ue001")
    t = html_to_text(t)
    t = str(escape(t)).replace("\ue000", "<b>").replace("\ue001", "</b>")
    return Markup(t)


# ── Sichere Ausgabe fremder Inhalte ──────────────────────────────────────────

_MD_TAGS = {"p", "br", "strong", "em", "b", "i", "ul", "ol", "li", "h2", "h3", "h4", "blockquote", "code", "pre",
            "a", "hr"}


def safe_markdown(text: str | None):
    """Markdown (z. B. aus einer KI-Zusammenfassung) -> HTML, bei dem nur harmlose Tags und http(s)-Links
    uebrig bleiben. Modelltexte koennen per Prompt-Injection aus beobachteten Beitraegen beliebiges HTML
    enthalten; deshalb wird nie ungefiltert ausgegeben."""
    import markdown as _md
    import nh3
    from markupsafe import Markup
    html = _md.markdown(text or "")
    clean = nh3.clean(html, tags=_MD_TAGS, attributes={"a": {"href", "title"}},
                      url_schemes={"http", "https"}, link_rel="noopener noreferrer nofollow")
    return Markup(clean)


def safe_href(url) -> str:
    """Nur http(s)- und seiteninterne Links ausgeben; alles andere (javascript:, data: ...) wird zu '#'."""
    u = (url or "").strip() if isinstance(url, str) else ""
    low = u.lower()
    if low.startswith(("https://", "http://")) or (u.startswith("/") and not u.startswith("//")) or u.startswith("#"):
        return u
    return "#"

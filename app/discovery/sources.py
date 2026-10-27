"""Discovery-Quellen. Jede liefert Found-Objekte; nichts hier schreibt in die DB."""
import logging
import re
import time
from collections import Counter
from pathlib import Path
from typing import Iterable
from urllib import robotparser
from urllib.parse import urlparse

import httpx

from app.discovery.links import Found, classify_url, extract_found, subpage_links, urls_in_text

logger = logging.getLogger(__name__)

UA = "afd-monitor-discovery/0.1 (oeffentliche Quellen, manuelle Freigabe)"
TIMEOUT = 20
MAX_BYTES = 2_000_000
MENTION_PLATFORMS = ("telegram", "x", "youtube")
SEEDS_FILE = Path(__file__).resolve().parent.parent / "refdata" / "discovery_seeds.txt"

# ── 1) Wikidata: AfD-Mandatstraeger mit oeffentlichen Kanaelen ────────────────
AFD_QID = "Q42575"  # Alternative fuer Deutschland
WIKIDATA_URL = "https://query.wikidata.org/sparql"
SPARQL = """
SELECT ?p ?pLabel ?tg ?yt ?x ?tt ?ig ?fb ?site WHERE {
  ?p p:P102 ?m . ?m ps:P102 wd:%s .
  FILTER NOT EXISTS { ?m pq:P582 [] }          # Mitgliedschaft nicht beendet
  ?p wdt:P31 wd:Q5 .
  ?p wdt:P39 ?amt .                            # hat/hatte ein Amt oder Mandat (nur Amtsträger)
  OPTIONAL { ?p wdt:P3789 ?tg } OPTIONAL { ?p wdt:P2397 ?yt } OPTIONAL { ?p wdt:P2002 ?x }
  OPTIONAL { ?p wdt:P7085 ?tt } OPTIONAL { ?p wdt:P2003 ?ig } OPTIONAL { ?p wdt:P2013 ?fb }
  OPTIONAL { ?p wdt:P856 ?site }
  FILTER(BOUND(?tg)||BOUND(?yt)||BOUND(?x)||BOUND(?tt)||BOUND(?ig)||BOUND(?fb)||BOUND(?site))
  SERVICE wikibase:label { bd:serviceParam wikibase:language "de,en". }
}""" % AFD_QID

_WD_TEMPLATES = {
    "tg": "https://t.me/{}", "yt": "https://www.youtube.com/channel/{}", "x": "https://x.com/{}",
    "tt": "https://www.tiktok.com/@{}", "ig": "https://www.instagram.com/{}",
    "fb": "https://www.facebook.com/{}",
}


def parse_wikidata(rows: list) -> tuple:
    """SPARQL-Bindings -> (Found-Liste, Webseiten-Liste). Rein funktional (testbar)."""
    found, sites = [], []
    for r in rows:
        label = r.get("pLabel", {}).get("value", "?")
        reason = f"Wikidata: {label} (AfD-Amtstraeger)"
        for key, tmpl in _WD_TEMPLATES.items():
            val = r.get(key, {}).get("value")
            if not val:
                continue
            c = classify_url(tmpl.format(val))
            if c:
                found.append(Found(c[1], c[0], reason, c[2]))
        site = r.get("site", {}).get("value")
        if site:
            sites.append((site, reason))
    return found, sites


def from_wikidata() -> tuple:
    r = httpx.get(WIKIDATA_URL, params={"query": SPARQL, "format": "json"},
                  headers={"User-Agent": UA, "Accept": "application/sparql-results+json"}, timeout=90)
    r.raise_for_status()
    return parse_wikidata(r.json()["results"]["bindings"])


# ── 2) Webseiten: Social-Links und RSS-Feeds von Kreisverbaenden & Co. ───────
def load_seeds() -> list:
    if not SEEDS_FILE.exists():
        return []
    out = []
    for line in SEEDS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line.startswith("http"):
            out.append((line, f"Webseite {urlparse(line).hostname}"))
    return out


def _allowed(client_cache: dict, url: str) -> bool:
    pu = urlparse(url)
    base = f"{pu.scheme}://{pu.netloc}"
    if base not in client_cache:
        rp = robotparser.RobotFileParser()
        try:
            resp = httpx.get(base + "/robots.txt", headers={"User-Agent": UA}, timeout=10, follow_redirects=True)
            rp.parse(resp.text.splitlines() if resp.status_code == 200 else [])
        except Exception:
            rp.parse([])
        client_cache[base] = rp
    return client_cache[base].can_fetch(UA, url)


def _get_html(url: str):
    with httpx.stream("GET", url, headers={"User-Agent": UA}, timeout=TIMEOUT, follow_redirects=True) as r:
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
            return None
        buf = b""
        for chunk in r.iter_bytes():
            buf += chunk
            if len(buf) > MAX_BYTES:
                break
        return buf.decode(r.encoding or "utf-8", errors="replace")


def from_websites(sites: Iterable, delay: float = 1.0, expand: bool = True, max_sites: int = 250) -> list:
    """Jede Seite + bis zu 4 passende Unterseiten (Impressum, Kontakt, ...) auswerten.
    expand: auf den Startseiten verlinkte andere AfD-Domains (Landes-/Kreisverbaende) gleich mit auswerten."""
    robots: dict = {}
    found: dict = {}
    queue = list(sites)
    done = {urlparse(u).hostname for u, _ in queue}
    i = 0
    while i < len(queue) and i < max_sites:
        url, reason = queue[i]
        i += 1
        try:
            if not _allowed(robots, url):
                logger.info("robots.txt verbietet %s", url)
                continue
            html = _get_html(url)
            if not html:
                continue
            pages = [(url, html)]
            for sub in subpage_links(html, url):
                time.sleep(delay)
                if _allowed(robots, sub) and (h := _get_html(sub)):
                    pages.append((sub, h))
            # Startseiten (nicht schon gefundene Verbandsseiten): verlinkte Landes-/Kreisverbaende mit aufnehmen,
            # auch von Unterseiten wie /landesverbaende -- nur eine Ebene tief, sonst laeuft die Suche aus dem Ruder
            if expand and reason.startswith(("Webseite", "Wikidata")):
                for page_url, page_html in pages:
                    for site in related_sites(page_html, page_url):
                        if urlparse(site).hostname not in done:
                            done.add(urlparse(site).hostname)
                            queue.append((site, f"Verbandsseite {urlparse(site).hostname} (verlinkt von {urlparse(url).hostname})"))
            for page_url, page_html in pages:
                for f in extract_found(page_html, page_url, reason):
                    found.setdefault(f.url, f)
        except Exception as e:
            logger.warning("Webseite %s: %s", url, e)
        time.sleep(delay)
    return list(found.values())


# ── 3) Erwaehnungen: t.me-Kanaele, die in gesammelten Posts verlinkt werden ──
def from_mentions(db, min_mentions: int = 3, days: int = 60) -> list:
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import select
    from app.models import Post

    since = datetime.now(timezone.utc) - timedelta(days=days)
    texts = db.scalars(
        select(Post.text).where(Post.text.ilike("%t.me/%")).where(Post.published_at >= since)
    )
    counts: Counter = Counter()
    kinds: dict = {}
    for t in texts:
        seen = set()
        for u in urls_in_text(t):
            c = classify_url(u)
            if c and c[2] in MENTION_PLATFORMS and c[1] not in seen:
                seen.add(c[1])
                counts[c[1]] += 1
                kinds[c[1]] = c
    return [
        Found(url, kinds[url][0], f"In {n} Posts der letzten {days} Tage verlinkt", kinds[url][2])
        for url, n in counts.most_common() if n >= min_mentions
    ]


# ── 4) Telegram-Weiterleitungen: Kanaele, aus denen beobachtete Kanaele weiterleiten ──
FORWARDS_KEY = "discovery:tg_forwards"


def record_forwards(db, forwards: dict, keep_days: int = 60) -> None:
    """Vom Telegram-Sammler aufgerufen: {weitergeleiteter_kanal: {beobachteter_kanal, ...}} aufsummieren.
    Liegt als JSON in app_state, damit keine Migration noetig ist."""
    import json
    from datetime import date, timedelta
    from app.models import AppState
    if not forwards:
        return
    row = db.get(AppState, FORWARDS_KEY)
    data = json.loads(row.value) if row and row.value else {}
    today = date.today().isoformat()
    for name, srcs in forwards.items():
        e = data.setdefault(name.lower(), {"name": name, "n": 0, "src": [], "last": today})
        e["n"] += len(srcs)
        e["src"] = sorted(set(e["src"]) | set(srcs))[:20]
        e["last"] = today
    cutoff = (date.today() - timedelta(days=keep_days)).isoformat()
    data = {k: v for k, v in data.items() if v.get("last", "") >= cutoff}
    value = json.dumps(data, ensure_ascii=False)
    if row:
        row.value = value
    else:
        db.add(AppState(key=FORWARDS_KEY, value=value))
    db.commit()


def from_forwards(db, min_sources: int = 2, min_count: int = 3) -> list:
    """Wer von mindestens min_sources verschiedenen beobachteten Kanaelen weitergeleitet wird, ist ein Kandidat."""
    import json
    from app.models import AppState
    row = db.get(AppState, FORWARDS_KEY)
    data = json.loads(row.value) if row and row.value else {}
    out = []
    for e in sorted(data.values(), key=lambda v: (-len(v["src"]), -v["n"])):
        if len(e["src"]) >= min_sources and e["n"] >= min_count:
            out.append(Found(f"https://t.me/{e['name']}", "telegram",
                             f"{e['n']}x weitergeleitet von {len(e['src'])} beobachteten Kanaelen "
                             f"({', '.join(e['src'][:5])})", "telegram"))
    return out


# ── 5) Verbandsseiten: von den Startseiten aus weitere AfD-Webseiten finden ──
AFD_HOST = re.compile(r"(^|\.)(afd|alternative-fuer|jungealternative|ja-)[\w.-]*\.de$|(^|\.)[\w-]*afd[\w-]*\.(de|org|info)$", re.I)


def related_sites(html: str, base_url: str, limit: int = 200) -> list:
    """Links auf andere AfD-Domains (Landes-/Kreisverbaende, Fraktionen) aus einer Seite."""
    try:
        import lxml.html
        doc = lxml.html.fromstring(html)
    except Exception:
        return []
    own = (urlparse(base_url).hostname or "").lower().removeprefix("www.")
    seen, out = set(), []
    for a in doc.xpath("//a[@href]"):
        pu = urlparse(a.get("href") or "")
        host = (pu.hostname or "").lower().removeprefix("www.")
        if pu.scheme not in ("http", "https") or not host or host == own or host in seen:
            continue
        if AFD_HOST.search(host):
            seen.add(host)
            out.append(f"{pu.scheme}://{pu.hostname}/")
            if len(out) >= limit:
                break
    return out

import logging
import re
from typing import Optional
from urllib.parse import urlparse

import httpx
import trafilatura
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.llm_batch import submit_and_wait
from app.models import LinkedResource, Post

logger = logging.getLogger(__name__)

URL_PATTERN = re.compile(r"https?://[^\s<>\"']+")
SKIPPED_DOMAINS = {
    "t.me", "telegram.me", "facebook.com", "www.facebook.com",
    "instagram.com", "www.instagram.com", "x.com", "twitter.com",
    "tiktok.com", "www.tiktok.com",
}
MAX_CONTENT_BYTES = 3_000_000
MAX_EXTRACTED_CHARS = 20_000
REQUEST_TIMEOUT = 15
USER_AGENT = "afd-monitor-linkfollower/0.1"

LLM_INPUT_CHARS = 4000       # reicht fuer 2-3 Saetze; laengere Eingaben kosten auf der CPU Minuten
LLM_BUDGET_SECONDS = 360     # Rest wartet auf den naechsten Lauf
LLM_SYSTEM = ("Charakterisiere diesen Artikel in 2-3 Saetzen fuer ein Monitoring-Dashboard. Paraphrase, kein Zitat. "
              "Sachlich. Deutsch. Antworte NUR mit den Saetzen -- keine Einleitung, keine Aufzaehlung, keine Ueberschrift.")
MAX_URL_LEN = 2048           # Spaltenbreite linked_resources.url

_PREAMBLE = re.compile(r"^\s*(hier\s+(ist|sind|eine|die)\b[^\n]*?:|zusammenfassung\s*:|paraphrase\s*:)\s*", re.I)


def clean_note(text):
    """Einleitungen wie 'Hier ist eine moegliche Paraphrase ...:' und Aufzaehlungszeichen entfernen."""
    if not text:
        return text
    t = _PREAMBLE.sub("", text.strip())
    lines = [re.sub(r"^\s*(?:[*\-\u2022]|\d+[.)])\s+", "", ln).strip() for ln in t.splitlines()]
    return " ".join(ln for ln in lines if ln)[:2000] or None


def extract_urls(text: str) -> list:
    seen: set = set()
    result = []
    for match in URL_PATTERN.findall(text):
        url = match.rstrip(").,;!?\"'")
        try:
            domain = urlparse(url).netloc.lower()
        except ValueError:                 # z. B. "Invalid IPv6 URL" bei eckigen Klammern im Link-Text
            continue
        if domain in SKIPPED_DOMAINS or url in seen or len(url) > MAX_URL_LEN:
            continue
        seen.add(url)
        result.append(url)
    return result


def process_pending_links(db: Session, limit: int = 40) -> int:
    pending = _get_pending(db, limit)
    fetched = []
    for post, url in pending:
        partial = _fetch_and_extract(post, url)
        if partial["extracted"] is None:
            _save(db, partial["resource_kwargs"])
        else:
            fetched.append(partial)

    if not fetched:
        return 0

    # model_key="triage" → Ollama llama3.2:3b (kostenlos, reicht fuer Kurzzusammenfassungen)
    results = submit_and_wait([
        {
            "custom_id": f"link-{i}",
            "model_key": "triage",
            "max_tokens": 300,
            "system": LLM_SYSTEM,
            "messages": [{"role": "user", "content": item["extracted"][:LLM_INPUT_CHARS]}],
        }
        for i, item in enumerate(fetched)
    ], budget_seconds=LLM_BUDGET_SECONDS)

    done = 0
    for i, item in enumerate(fetched):
        if f"link-{i}" not in results:          # nicht angefragt (Budget/Ausfall) -> bleibt offen
            continue
        done += _save(db, dict(
            post_id=item["post"].id, url=item["url"], domain=item["domain"],
            status="ok", title=item["title"], extracted_text=item["extracted"],
            llm_note=clean_note(results.get(f"link-{i}")),
        ))
    logger.info("Link-Follower: %d Links verarbeitet%s", done,
                f", {len(fetched) - done} auf den naechsten Lauf verschoben" if done < len(fetched) else "")
    return done


def _save(db: Session, kw: dict) -> int:
    """Einzeln speichern: ein kaputter Datensatz soll nicht alle anderen des Laufs mitreissen."""
    kw = dict(kw)
    for col, n in (("domain", 256), ("title", 512), ("error_message", 512)):
        if kw.get(col):
            kw[col] = kw[col][:n]
    try:
        db.add(LinkedResource(**kw))
        db.commit()
        return 1
    except Exception as exc:
        db.rollback()
        logger.warning("Link nicht gespeichert (%s): %s", str(kw.get("url"))[:120], str(exc).splitlines()[0][:200])
        return 0


def _get_pending(db: Session, limit: int) -> list:
    already = {(pid, url) for pid, url in db.execute(select(LinkedResource.post_id, LinkedResource.url))}
    pending = []
    for post in db.scalars(select(Post).where(Post.is_filtered_out.is_(False))):
        for url in extract_urls(post.text):
            if (post.id, url) not in already:
                pending.append((post, url))
                if len(pending) >= limit:
                    return pending
    return pending


def _fetch_and_extract(post: Post, url: str) -> dict:
    domain = urlparse(url).netloc.lower()
    if domain in SKIPPED_DOMAINS:
        return {"extracted": None, "resource_kwargs": dict(
            post_id=post.id, url=url, domain=domain, status="skipped"
        )}
    try:
        html = _fetch(url)
    except Exception as exc:
        return {"extracted": None, "resource_kwargs": dict(
            post_id=post.id, url=url, domain=domain, status="error", error_message=str(exc)[:500]
        )}
    if not html:
        return {"extracted": None, "resource_kwargs": dict(
            post_id=post.id, url=url, domain=domain, status="skipped", error_message="kein HTML"
        )}
    extracted = trafilatura.extract(html, include_comments=False, include_tables=False, favor_precision=True)
    metadata = trafilatura.extract_metadata(html)
    title = metadata.title if metadata else None
    if not extracted:
        return {"extracted": None, "resource_kwargs": dict(
            post_id=post.id, url=url, domain=domain, status="skipped",
            title=title, error_message="kein Text",
        )}
    return {"post": post, "url": url, "domain": domain, "title": title, "extracted": extracted[:MAX_EXTRACTED_CHARS]}


class BlockedURL(Exception):
    pass


def _check_public(request: httpx.Request) -> None:
    """Nur oeffentliche http(s)-Ziele -- auch nach jeder Weiterleitung. Links in beobachteten Beitraegen
    duerfen den Server nicht auf interne Dienste (ollama, rss-bridge, db, Cloud-Metadaten) lenken."""
    import ipaddress
    import socket
    if request.url.scheme not in ("http", "https"):
        raise BlockedURL(f"Schema {request.url.scheme} nicht erlaubt")
    host = request.url.host
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError as e:
        raise BlockedURL(f"{host} nicht aufloesbar") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            raise BlockedURL(f"{host} zeigt auf eine interne Adresse")


def _fetch(url: str) -> Optional[str]:
    with httpx.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=REQUEST_TIMEOUT,
        follow_redirects=True,
        event_hooks={"request": [_check_public]},
    ) as client:
        with client.stream("GET", url) as r:
            r.raise_for_status()
            if "text/html" not in r.headers.get("content-type", ""):
                return None
            chunks, total = [], 0
            for chunk in r.iter_bytes():
                total += len(chunk)
                if total > MAX_CONTENT_BYTES:
                    break
                chunks.append(chunk)
            return b"".join(chunks).decode(r.encoding or "utf-8", errors="replace")

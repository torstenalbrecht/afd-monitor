"""Narrativ-Radar: gleiche Erzaehlungen in verschiedenen Kanaelen sichtbar machen.

Die Koordinations-Erkennung findet *identische* Texte. Hier geht es um *aehnliche* Aussagen:
Posts aus mehreren Kanaelen, die dasselbe Thema mit unterschiedlichen Worten transportieren.

Methode (ohne KI, nachvollziehbar, deterministisch):
1. Tokens: Kleinbuchstaben, ohne URLs/Stopwoerter, grobes Stemming.
2. Gewichte: TF-IDF ueber den betrachteten Zeitraum (Allerweltswoerter zaehlen kaum).
3. Greedy-Clustering in zeitlicher Reihenfolge: ein Post kommt in das aehnlichste Cluster
   (Kosinus-Aehnlichkeit zum Cluster-Zentroid), sonst startet er ein neues. Ein Inverted Index
   haelt das schnell (kein Vergleich aller Paare).
4. Ein Cluster ist ein "Narrativ", wenn es genug Posts aus mindestens zwei *verschiedenen* Kanaelen hat.
5. Zu jedem Narrativ wird per Stichwort-Ueberlappung ein moeglicherweise passender Faktencheck gesucht.

Das Ergebnis ist eine Heuristik: Die Seite zeigt immer die Original-Posts als Beleg und kennzeichnet
Faktencheck-Zuordnungen als "moeglicherweise passend".
"""
from app.textclean import html_to_text
import logging
import math
import os
import re
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# Nur Quellen, in denen Akteure selbst kommunizieren. Presse, Bundestags-Protokolle,
# Spenden und Lobbyregister sind keine "Erzaehlungen" im hier gemeinten Sinn.
INCLUDE_SOURCES = ("telegram", "tiktok", "rss")
INCLUDE_SOURCE_PREFIXES = ("landtag_",)

MIN_TEXT_LENGTH = 60
SIM_THRESHOLD = float(os.environ.get("NARRATIVE_SIM_THRESHOLD", "0.22"))   # Kosinus zum Cluster-Zentroid; hoeher = strenger
MIN_SHARED_TERMS = 3       # so viele gewichtige Woerter muessen gemeinsam sein
MIN_POSTS = 3
MIN_CHANNELS = 2
MAX_POSTS = 20000          # Sicherheitsgrenze fuer Laufzeit/Speicher
COMMON_DF_RATIO = 0.15     # Woerter in >15 % aller Posts gelten als Allerweltswoerter

STOPWORDS = frozenset("""
aber alle allem allen aller alles also andere anderen auch auf aus bald bei beim beide beiden bereits besser bin bis
bitte dabei dadurch dafuer dagegen daher damit danach dann daran darauf daraus darf darum das dass davon dazu dein
deine dem den denn der deren des deshalb dessen die dies diese diesem diesen dieser dieses doch dort durch eben ehe eher
eigene eigenen eigentlich ein eine einem einen einer eines einfach einmal erst etwa etwas euch euer fast fuer gegen
geht gern gibt gleich haben habe hat hatte hatten heute hier hin hinter ich ihm ihn ihnen ihr ihre ihrem ihren ihrer
immer indem ins ist jede jedem jeden jeder jedes jedoch jetzt kann kein keine keinen koennen koennte machen macht mal man
manche mehr mein meine mich mir mit muss muessen nach nachdem nein nicht nichts noch nun nur oder ohne schon sehr sein
seine seinem seinen seiner seit sich sie sind soll sollen sollte sondern sonst sowie sowohl statt ueber um und uns unser
unsere unter viel viele vom von vor waehrend war waren warum was weil weiter welche wenn wer werden wie wieder will wir
wird wirklich wissen wo wollen wollte wurde wurden zum zur zwar zwischen
heute gestern morgen video mehr neue neuen neuer neues jahre jahren jahr prozent euro
""".split())

# Umlaute/ß werden vor dem Vergleich vereinheitlicht
_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_STOP_FOLDED = frozenset(w.translate(_FOLD) for w in STOPWORDS)
_SUFFIXES = ("ungen", "ung", "keit", "heit", "lich", "isch", "chen", "ten", "en", "er", "es", "em", "et", "te", "e", "n", "s", "t")
_WORD = re.compile(r"[a-zäöüß]{4,}")
_URL = re.compile(r"https?://\S+|www\.\S+")


def _stem(w: str) -> str:
    for suf in _SUFFIXES:
        if len(w) - len(suf) >= 5 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def tokenize(text_raw: str) -> list:
    t = _URL.sub(" ", (text_raw or "").lower())
    out = []
    for w in _WORD.findall(t):
        w = w.translate(_FOLD)
        if w in _STOP_FOLDED:
            continue
        out.append(_stem(w))
    return out


@dataclass
class Item:
    id: str
    text: str
    channel: str              # "quelle:kanal"
    published_at: datetime
    url: str | None = None
    source: str = ""
    category: str | None = None


@dataclass
class Narrative:
    terms: list
    items: list
    weights: dict = field(repr=False, default_factory=dict)
    checks: list = field(default_factory=list)

    @property
    def post_count(self) -> int:
        return len(self.items)

    @property
    def channels(self) -> set:
        return {i.channel for i in self.items}

    @property
    def first_seen(self) -> datetime:
        return min(i.published_at for i in self.items)

    @property
    def last_seen(self) -> datetime:
        return max(i.published_at for i in self.items)

    def recent(self, now: datetime, hours: int = 24) -> int:
        return sum(1 for i in self.items if i.published_at >= now - timedelta(hours=hours))

    def rising(self, now: datetime) -> bool:
        r = self.recent(now)
        return r >= 2 and r / self.post_count >= 0.4


def _cos_parts(vec_a: dict, vec_b: dict):
    small, big = (vec_a, vec_b) if len(vec_a) <= len(vec_b) else (vec_b, vec_a)
    shared = [t for t in small if t in big]
    dot = sum(small[t] * big[t] for t in shared)
    return dot, shared


def cluster_items(items: list, threshold: float = SIM_THRESHOLD, min_shared: int = MIN_SHARED_TERMS) -> list:
    """Gruppiert Items; liefert ALLE Cluster (auch Einzelposts) als Narrative."""
    items = sorted(items, key=lambda i: i.published_at)[:MAX_POSTS]
    toks = [Counter(tokenize(i.text)) for i in items]
    n = len(items)
    if n == 0:
        return []

    df = Counter()
    for c in toks:
        df.update(c.keys())
    common_cut = COMMON_DF_RATIO * n if n >= 40 else n + 1
    # Woerter, die nur ein einziges Mal vorkommen, koennen nichts verbinden, verduennen aber die
    # Aehnlichkeit langer Posts -> halbes Gewicht.
    idf = {t: (math.log((n + 1) / (d + 1)) + 1.0) * (0.5 if d == 1 else 1.0)
           for t, d in df.items() if d <= common_cut}

    vecs = []
    for c in toks:
        v = {t: (1 + math.log(f)) * idf[t] for t, f in c.items() if t in idf}
        vecs.append(v)

    clusters = []          # {"vec": dict, "norm": float, "idx": [item indices]}
    index = defaultdict(set)   # token -> cluster ids (nur Woerter, die in >= 2 Posts vorkommen)
    for i, v in enumerate(vecs):
        pnorm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        cand = Counter()
        for t in v:
            if df[t] >= 2:
                for cid in index.get(t, ()):
                    cand[cid] += 1
        best, best_sim = None, 0.0
        for cid, cnt in cand.items():
            if cnt < min_shared:
                continue
            cl = clusters[cid]
            dot, shared = _cos_parts(v, cl["vec"])
            if len(shared) < min_shared:
                continue
            sim = dot / (pnorm * cl["norm"])
            if sim > best_sim:
                best, best_sim = cid, sim
        if best is not None and best_sim >= threshold:
            cl = clusters[best]
            for t, w in v.items():
                cl["vec"][t] = cl["vec"].get(t, 0.0) + w
            cl["norm"] = math.sqrt(sum(x * x for x in cl["vec"].values())) or 1.0
            cl["idx"].append(i)
            cid = best
        else:
            cid = len(clusters)
            clusters.append({"vec": dict(v), "norm": pnorm, "idx": [i]})
        for t in v:
            if df[t] >= 2:
                index[t].add(cid)

    out = []
    for cl in clusters:
        top = sorted(cl["vec"].items(), key=lambda kv: -kv[1])
        out.append(Narrative(terms=[t for t, _ in top[:12]],
                             items=[items[i] for i in cl["idx"]],
                             weights=dict(top[:30])))
    return out


def select_narratives(clusters: list, min_posts: int = MIN_POSTS, min_channels: int = MIN_CHANNELS) -> list:
    keep = [c for c in clusters if c.post_count >= min_posts and len(c.channels) >= min_channels]
    keep.sort(key=lambda c: (len(c.channels), c.post_count, c.last_seen), reverse=True)
    return keep


def match_checks(narr: Narrative, checks: list, min_shared: int = 3, limit: int = 2) -> list:
    """checks: Dicts mit titel, summary, url, quelle, bewertung, published_at."""
    top = set(narr.terms[:10])
    scored = []
    for ch in checks:
        ct = set(tokenize((ch.get("titel") or "") + " " + (ch.get("summary") or "")))
        shared = top & ct
        if len(shared) >= min_shared:
            scored.append((len(shared), ch))
    scored.sort(key=lambda s: -s[0])
    return [c for _, c in scored[:limit]]


# ── Daten laden ──────────────────────────────────────────────────────────────

def load_items(db: Session, days: int) -> list:
    from app.models import Post
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    rows = db.execute(
        select(Post.id, Post.text, Post.source, Post.channel_or_account, Post.published_at, Post.url, Post.category)
        .where(Post.is_filtered_out.is_(False))
        .where(Post.published_at >= cutoff)
        .order_by(Post.published_at.desc())
        .limit(MAX_POSTS * 2)
    ).all()
    items = []
    for r in rows:
        if not r.text or len(html_to_text(r.text)) < MIN_TEXT_LENGTH:
            continue
        if not (r.source in INCLUDE_SOURCES or r.source.startswith(INCLUDE_SOURCE_PREFIXES)):
            continue
        ts = r.published_at if r.published_at.tzinfo else r.published_at.replace(tzinfo=timezone.utc)
        items.append(Item(id=str(r.id), text=html_to_text(r.text), channel=f"{r.source}:{r.channel_or_account}",
                          published_at=ts, url=r.url, source=r.source, category=r.category))
    return items


def load_checks(db: Session, days: int = 120) -> list:
    """Faktenchecks (Tabelle wird vom Faktencheck-Matcher gepflegt). Fehlt sie, gibt es eben keine."""
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        rows = db.execute(text(
            "SELECT titel, quelle, url, published_at, summary, bewertung FROM faktenchecks "
            "WHERE published_at >= :c ORDER BY published_at DESC LIMIT 500"), {"c": cutoff}).fetchall()
        return [dict(titel=r[0], quelle=r[1], url=r[2], published_at=r[3], summary=r[4], bewertung=r[5])
                for r in rows]
    except Exception:
        db.rollback()
        return []


# ── Oeffentliche API ─────────────────────────────────────────────────────────

def _excerpt(t: str, n: int = 280) -> str:
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _samples(narr: Narrative, k: int = 5) -> list:
    """Belege: je Kanal hoechstens ein Post, frueheste zuerst."""
    seen, out = set(), []
    for it in sorted(narr.items, key=lambda i: i.published_at):
        if it.channel in seen:
            continue
        seen.add(it.channel)
        out.append(it)
        if len(out) >= k:
            break
    return out


def to_dict(narr: Narrative, now: datetime) -> dict:
    first = min(narr.items, key=lambda i: i.published_at)
    return {
        "terms": narr.terms[:6],
        "post_count": narr.post_count,
        "channel_count": len(narr.channels),
        "sources": sorted({i.source.split("_")[0] for i in narr.items}),
        "first_seen": narr.first_seen.isoformat(),
        "last_seen": narr.last_seen.isoformat(),
        "last_24h": narr.recent(now),
        "rising": narr.rising(now),
        "first_channel": first.channel,
        "samples": [{"channel": s.channel, "published_at": s.published_at.isoformat(),
                     "text": _excerpt(s.text), "url": s.url,
                     "umfeld": s.category == "umfeld"} for s in _samples(narr)],
        "umfeld_channels": len({i.channel for i in narr.items if i.category == "umfeld"}),
        "checks": [{"titel": c["titel"], "quelle": c["quelle"], "url": c["url"], "bewertung": c["bewertung"]}
                   for c in narr.checks],
    }


def compute(db: Session, days: int = 7, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    t0 = time.time()
    items = load_items(db, days)
    narratives = select_narratives(cluster_items(items))
    checks = load_checks(db)
    for nv in narratives:
        nv.checks = match_checks(nv, checks)
    result = {
        "days": days,
        "generated_at": now.isoformat(),
        "analysed_posts": len(items),
        "narratives": [to_dict(nv, now) for nv in narratives[:40]],
    }
    logger.info("Narrative: %d Posts -> %d Narrative (%.1fs)", len(items), len(narratives), time.time() - t0)
    return result


_cache: dict = {}
_lock = threading.Lock()
CACHE_TTL = 600


def get_cached(db: Session, days: int = 7, refresh: bool = False) -> dict:
    """10 Minuten im Prozess zwischengespeichert; ein Lock verhindert parallele Neuberechnung."""
    days = max(1, min(int(days), 30))
    hit = _cache.get(days)
    if refresh and hit and time.time() - hit[0] < 60:
        refresh = False          # Neuberechnung hoechstens einmal pro Minute (Schutz vor Dauer-Refresh)
    if hit and not refresh and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    with _lock:
        hit = _cache.get(days)
        if hit and not refresh and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
        res = compute(db, days)
        _cache[days] = (time.time(), res)
        return res

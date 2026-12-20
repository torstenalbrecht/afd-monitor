"""Quellen-Gesundheit: Laeuft die Sammlung noch, und welche Kanaele sind verstummt?

Zwei Ebenen, damit ein Ausfall nicht als Flut von Einzelmeldungen endet:
1. Pipeline-Stufen (je Quelle/Job): Wann kam zuletzt etwas Neues an?
2. Einzelne Kanaele: Stille relativ zum eigenen Rhythmus des Kanals.
   Ist die ganze Quelle ausgefallen, wird das der Pipeline zugeschrieben, nicht dem Kanal.

Die Schwellen sind Annahmen (Stunden) und stehen in STAGES -- bei Bedarf dort anpassen.
"""
import json
import logging
import os
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

OK, WARN, STALE, UNKNOWN = "ok", "warn", "stale", "unknown"
_RANK = {OK: 0, UNKNOWN: 1, WARN: 2, STALE: 3}

# (Schluessel-Praefix der Post.source, Anzeigename, Warnung nach h, Ausfall nach h)
POST_SOURCES = [
    ("telegram", "Telegram", 6, 24),
    ("tiktok", "TikTok", 24, 72),
    ("rss", "RSS-Feeds", 12, 48),
    ("presse", "Presse", 24, 72),
    ("landtag_", "Landtage", 96, 24 * 10),   # misst den letzten NEUEN Beitrag; Wochenenden und Parlamentsferien sind ruhig
    ("bundestag_dip", "Bundestag DIP", 72, 24 * 10),
    ("bundestag", "Bundestag Plenar", 24 * 7, 24 * 21),
]
DEFAULT_POST_THRESHOLD = (24, 72)
# Weitere Jobs: (Schluessel, Anzeigename, Warnung h, Ausfall h)
JOB_STAGES = [
    ("summary", "Tageszusammenfassung", 30, 72),
    ("channel_stats", "Abonnentenzahlen", 6, 24),
    ("youtube", "YouTube-Videos (zuletzt neues Video)", 72, 24 * 7),
    ("faktenchecks", "Faktenchecks", 48, 24 * 7),
    ("reactions", "Reaktions-Messung", 12, 48),
    ("blog", "Blog-Beitraege", 30, 72),
    ("abgeordnetenwatch", "abgeordnetenwatch (Mandate/Abstimmungen)", 36, 96),
    ("meta_ads", "Meta-Werbebibliothek", 36, 96),
    ("oparl", "Kommunalparlamente (OParl)", 36, 96),
]
# Stille eines Kanals: Mindestgrenzen in Tagen und Vielfaches des typischen Abstands
CHANNEL_WARN_DAYS, CHANNEL_STALE_DAYS = 7, 21
CHANNEL_WARN_FACTOR, CHANNEL_STALE_FACTOR = 5, 10
NEW_CHANNEL_GRACE_DAYS = 7


@dataclass
class Stage:
    key: str
    label: str
    status: str
    last_at: datetime | None
    detail: str = ""


@dataclass
class ChannelHealth:
    kind: str
    handle: str
    status: str
    last_at: datetime | None
    cause: str = ""          # "" | "pipeline" (Quelle insgesamt ausgefallen)
    detail: str = ""


@dataclass
class Report:
    generated_at: datetime
    stages: list = field(default_factory=list)
    channels: list = field(default_factory=list)
    unchecked: dict = field(default_factory=dict)       # kind -> Anzahl (nicht zuordenbar)

    @property
    def problems(self) -> list:
        """Stabile Schluessel der aktuellen Probleme (fuer Aenderungserkennung)."""
        keys = [f"stage:{s.key}:{s.status}" for s in self.stages if s.status in (WARN, STALE)]
        # Kanaele bewusst als EIN Schluessel: das erste verstummte Kanal meldet sich, weitere
        # stehen in der taeglichen Erinnerung -- sonst wuerde jeder seltene Poster einen Alarm ausloesen.
        if self.silent_channels:
            keys.append("chan:silent")
        return sorted(keys)

    @property
    def silent_channels(self) -> list:
        return [c for c in self.channels if c.status == STALE and not c.cause]


def _aware(dt):
    if dt is None:
        return None
    if isinstance(dt, str):          # sqlite liefert bei text()-Abfragen rohe Strings statt datetime
        dt = datetime.fromisoformat(dt)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def age_status(last: datetime | None, now: datetime, warn_h: float, stale_h: float) -> str:
    if last is None:
        return UNKNOWN
    age_h = (now - _aware(last)).total_seconds() / 3600
    return STALE if age_h >= stale_h else WARN if age_h >= warn_h else OK


def humanize(last: datetime | None, now: datetime) -> str:
    if last is None:
        return "nie"
    s = (now - _aware(last)).total_seconds()
    if s < 3600:
        return f"vor {int(s // 60)} Min."
    if s < 86400:
        return f"vor {int(s // 3600)} Std."
    return f"vor {int(s // 86400)} Tagen"


def silence_status(last: datetime | None, gaps_h: list, now: datetime, added_at: datetime | None = None) -> str:
    """Stille eines Kanals relativ zu seinem eigenen Rhythmus (Median der letzten Abstaende)."""
    if last is None:
        if added_at and (now - _aware(added_at)).days < NEW_CHANNEL_GRACE_DAYS:
            return OK
        return STALE if added_at else UNKNOWN
    silence_h = (now - _aware(last)).total_seconds() / 3600
    typical = statistics.median(gaps_h) if len(gaps_h) >= 4 else None
    warn = CHANNEL_WARN_DAYS * 24
    stale = CHANNEL_STALE_DAYS * 24
    if typical:
        warn = max(warn, CHANNEL_WARN_FACTOR * typical)
        stale = max(stale, CHANNEL_STALE_FACTOR * typical)
    return STALE if silence_h >= stale else WARN if silence_h >= warn else OK


def _scalar(db: Session, stmt_or_text, params=None):
    """Fehlende Tabelle/Spalte darf den Bericht nicht kippen."""
    try:
        return db.execute(stmt_or_text, params or {}).scalar()
    except Exception:
        db.rollback()
        return None


def _stage_for_posts(db: Session, now: datetime) -> list:
    from app.models import Post
    cutoff = now - timedelta(days=60)
    try:
        rows = db.execute(select(Post.source, func.max(Post.collected_at))
                          .where(Post.published_at >= cutoff).group_by(Post.source)).all()
    except Exception:
        db.rollback()
        rows = []
    latest: dict = {}
    for src, ts in rows:
        latest[src] = max(filter(None, [latest.get(src), _aware(ts)]), default=None)
    stages = []
    used = set()
    for prefix, label, w, s in POST_SOURCES:
        members = [k for k in latest if k.startswith(prefix) and k not in used
                   and not (prefix == "bundestag" and k.startswith("bundestag_dip"))]
        used.update(members)
        last = max((latest[k] for k in members), default=None)
        st = age_status(last, now, w, s)
        stages.append(Stage(f"posts:{prefix.rstrip('_')}", label, st, last,
                            humanize(last, now) if last else "noch keine Daten (60 Tage)"))
    return stages


def _job_last(db: Session, key: str):
    from app import models as m
    q = {
        "summary": select(func.max(m.DailySummary.generated_at)).execution_options(entwuerfe=True),
        "channel_stats": select(func.max(m.ChannelStat.recorded_at)),
        "youtube": select(func.max(m.YoutubeVideo.collected_at)),
    }
    if key == "reactions":     # Der Job schreibt je nach Lauf Snapshots und/oder Reaktions-Zeilen
        vals = [_aware(_scalar(db, select(func.max(m.PostReactionSnapshot.snapshot_at)))),
                _aware(_scalar(db, select(func.max(m.PostReaction.fetched_at))))]
        return max((v for v in vals if v), default=None)
    if key == "faktenchecks":
        # Letzter erfolgreicher Lauf zaehlt; ruhige Tage ohne neue Faktenchecks sind kein Ausfall
        run = _aware(_scalar(db, text("SELECT updated_at FROM app_state WHERE key = 'lastrun:faktenchecks'")))
        new = _aware(_scalar(db, text("SELECT max(created_at) FROM faktenchecks")))
        return max((v for v in (run, new) if v), default=None)
    if key == "abgeordnetenwatch":
        return _scalar(db, select(func.max(m.AwMandate.updated_at)))
    if key == "meta_ads":
        return _scalar(db, text("SELECT updated_at FROM app_state WHERE key = 'lastrun:meta_ads'"))
    if key == "oparl":
        return _scalar(db, text("SELECT max(updated_at) FROM app_state WHERE key LIKE 'oparl:%'"))
    if key == "blog":
        # app_state-Schluessel "blog:<datum>", von app.blog.daily_blog.run() geschrieben
        return _scalar(db, text("SELECT max(updated_at) FROM app_state WHERE key LIKE 'blog:%'"))
    return _scalar(db, q[key])


def _table_exists(db: Session, name: str) -> bool:
    """Nur fuer die Diagnose: faktenchecks/post_faktenchecks sind kein SQLAlchemy-Modell
    und laufen nicht ueber Alembic, sondern werden per Hand angelegt -- bei einem
    Serverumzug wird das leicht vergessen, und die Tabelle fehlt dann einfach."""
    return bool(_scalar(db, text("SELECT to_regclass(:n)"), {"n": name}))


def _channel_health(db: Session, now: datetime, stage_status: dict) -> tuple:
    from app.models import MonitoredChannel, Post, YoutubeChannel, YoutubeVideo
    out, unchecked = [], {}
    try:
        channels = list(db.scalars(select(MonitoredChannel).where(MonitoredChannel.active.is_(True))))
        yt = list(db.scalars(select(YoutubeChannel).where(YoutubeChannel.active.is_(True))))
    except Exception:
        db.rollback()
        return out, unchecked

    cutoff = now - timedelta(days=120)
    last_by = {}
    try:
        for src, ch, ts in db.execute(
                select(Post.source, Post.channel_or_account, func.max(Post.published_at))
                .where(Post.published_at >= cutoff).group_by(Post.source, Post.channel_or_account)):
            last_by[(src, ch)] = _aware(ts)
    except Exception:
        db.rollback()

    def gaps(stmt):
        try:
            ts = sorted((_aware(r[0]) for r in db.execute(stmt)), reverse=True)
        except Exception:
            db.rollback()
            return []
        return [(a - b).total_seconds() / 3600 for a, b in zip(ts, ts[1:])]

    for c in channels:
        if c.kind not in ("telegram", "tiktok"):
            unchecked[c.kind] = unchecked.get(c.kind, 0) + 1     # RSS u. a.: Kanalname != Handle
            continue
        last = last_by.get((c.kind, c.handle))
        g = []
        if last is None or (now - last).days >= CHANNEL_WARN_DAYS:
            g = gaps(select(Post.published_at).where(Post.source == c.kind)
                     .where(Post.channel_or_account == c.handle)
                     .order_by(Post.published_at.desc()).limit(20))
        st = silence_status(last, g, now, c.added_at)
        cause = "pipeline" if stage_status.get(f"posts:{c.kind}") == STALE and st != OK else ""
        out.append(ChannelHealth(c.kind, c.handle, st, last, cause,
                                 humanize(last, now) if last else "noch kein Post"))
    for c in yt:
        try:
            last = _aware(db.scalar(select(func.max(YoutubeVideo.published_at))
                                    .where(YoutubeVideo.channel_id == c.channel_id)))
        except Exception:
            db.rollback()
            last = None
        g = gaps(select(YoutubeVideo.published_at).where(YoutubeVideo.channel_id == c.channel_id)
                 .where(YoutubeVideo.published_at.is_not(None))
                 .order_by(YoutubeVideo.published_at.desc()).limit(20)) if last else []
        st = silence_status(last, g, now, c.added_at)
        cause = "pipeline" if stage_status.get("youtube") == STALE and st != OK else ""
        out.append(ChannelHealth("youtube", c.channel_name or c.channel_id, st, last, cause,
                                 humanize(last, now) if last else "noch kein Video"))
    out.sort(key=lambda x: (-_RANK[x.status], x.kind, x.handle))
    return out, unchecked


def build_report(db: Session, now: datetime | None = None) -> Report:
    now = now or datetime.now(timezone.utc)
    rep = Report(generated_at=now)
    rep.stages = _stage_for_posts(db, now)
    for key, label, w, s in JOB_STAGES:
        last = _aware(_job_last(db, key))
        detail = humanize(last, now) if last else "noch keine Daten"
        if key == "faktenchecks":
            if last is None and not _table_exists(db, "faktenchecks"):
                detail = "Tabelle 'faktenchecks' existiert nicht (kein Alembic-Modell, von Hand anzulegen)"
            elif last:
                newest = _aware(_scalar(db, text("SELECT max(created_at) FROM faktenchecks")))
                detail = f"letzter Lauf {humanize(last, now)}, neuester Faktencheck {humanize(newest, now)}"
        rep.stages.append(Stage(key, label, age_status(last, now, w, s), last, detail))
    rep.stages += _faktencheck_stages(db, now)
    rep.channels, rep.unchecked = _channel_health(db, now, {s.key: s.status for s in rep.stages})
    return rep


FEED_WARN_H, FEED_STALE_H = 48, 24 * 5        # Feed nicht erreichbar seit ...
MATCH_WARN_H, MATCH_STALE_H = 48, 24 * 7       # Abgleich mit den Beitraegen zuletzt gelaufen vor ...


def _faktencheck_stages(db: Session, now: datetime) -> list:
    """Je Faktencheck-Quelle eine Zeile (erreichbar? liefert sie?) und eine fuer den Abgleich mit den Beitraegen."""
    from app.models import AppState
    from app.pipeline.faktencheck_matcher import FAKTENCHECK_FEEDS, FEED_STATE_PREFIX, MATCH_KEY
    stages = []
    for quelle, _, _ in FAKTENCHECK_FEEDS:
        try:
            row = db.get(AppState, FEED_STATE_PREFIX + quelle)
        except Exception:
            db.rollback()
            row = None
        v = json.loads(row.value) if row and row.value else {}
        last_ok = _aware(datetime.fromisoformat(v["last_ok"])) if v.get("last_ok") else None
        if not v:
            st, detail = UNKNOWN, "noch kein Lauf"
        elif v.get("ok"):
            st = OK
            detail = f"erreichbar {humanize(last_ok, now)}, {v.get('eintraege', '?')} Einträge, davon {v.get('relevant', 0)} AfD-relevant"
            if v.get("entdeckt"):
                detail += f" (Feed über die Webseite gefunden: {v.get('feed')})"
        else:
            st = age_status(last_ok, now, FEED_WARN_H, FEED_STALE_H) if last_ok else WARN
            since = _aware(datetime.fromisoformat(v["fail_since"])) if v.get("fail_since") else None
            detail = f"{v.get('grund', 'Fehler')} seit {humanize(since, now).removeprefix('vor ')}" + \
                     (f", zuletzt erreichbar {humanize(last_ok, now)}" if last_ok else ", noch nie erreichbar")
        stages.append(Stage(f"faktencheck:{quelle}", f"Faktencheck-Quelle {quelle}", st, last_ok, detail))
    try:
        row = db.get(AppState, MATCH_KEY)
    except Exception:
        db.rollback()
        row = None
    last = _aware(row.updated_at) if row else None
    v = json.loads(row.value) if row and row.value else {}
    detail = (f"zuletzt {humanize(last, now)}: {v.get('verknuepft', 0)} Verknüpfungen aus {v.get('faktenchecks', 0)} Faktenchecks"
              if last else "noch kein Lauf")
    stages.append(Stage("faktencheck:abgleich", "Faktencheck-Abgleich mit Beiträgen",
                        age_status(last, now, MATCH_WARN_H, MATCH_STALE_H), last, detail))
    return stages


# ── Zustand und Benachrichtigung ────────────────────────────────────────────

STATE_KEY = "health_problems"
REMIND_AFTER = timedelta(hours=24)


def _load_state(db: Session) -> dict:
    from app.models import AppState
    row = db.get(AppState, STATE_KEY)
    try:
        return json.loads(row.value) if row else {}
    except ValueError:
        return {}


def _save_state(db: Session, state: dict) -> None:
    from app.models import AppState
    row = db.get(AppState, STATE_KEY)
    payload = json.dumps(state)
    if row:
        row.value, row.updated_at = payload, datetime.now(timezone.utc)
    else:
        db.add(AppState(key=STATE_KEY, value=payload, updated_at=datetime.now(timezone.utc)))
    db.commit()


def decide_notification(problems: list, state: dict, now: datetime):
    """Liefert ("new"|"remind"|"resolved"|None, neuer_state). Meldet nur bei Aenderung/taeglich."""
    prev = set(state.get("keys", []))
    cur = set(problems)
    last_sent = state.get("notified_at")
    last_sent = datetime.fromisoformat(last_sent) if last_sent else None
    if cur - prev:
        return "new", {"keys": sorted(cur), "notified_at": now.isoformat()}
    if prev and not cur:
        return "resolved", {"keys": [], "notified_at": now.isoformat()}
    if cur and (last_sent is None or now - last_sent >= REMIND_AFTER):
        return "remind", {"keys": sorted(cur), "notified_at": now.isoformat()}
    return None, {"keys": sorted(cur), "notified_at": state.get("notified_at")}


def format_message(kind: str, rep: Report) -> str:
    head = {"new": "Quellen-Gesundheit: neues Problem", "remind": "Quellen-Gesundheit: Problem besteht weiter",
            "resolved": "Quellen-Gesundheit: alles wieder in Ordnung"}[kind]
    if kind == "resolved":
        return head
    lines = [head]
    for s in rep.stages:
        if s.status in (WARN, STALE):
            lines.append(f"{'AUSFALL' if s.status == STALE else 'verzögert'}: {s.label} (zuletzt {s.detail})")
    silent = rep.silent_channels
    if silent:
        lines.append(f"{len(silent)} Kanäle verstummt, z. B. " + ", ".join(c.handle for c in silent[:5]))
    return "\n".join(lines)[:1500]


def send_notification(title: str, message: str) -> bool:
    """An alle eingerichteten Kanaele (ntfy, Telegram, Signal), siehe app/notify.py."""
    from app import notify
    return notify.send(title, message)


def run_check(db: Session, notify: bool = True, now: datetime | None = None, sender=send_notification) -> Report:
    now = now or datetime.now(timezone.utc)
    rep = build_report(db, now)
    kind, new_state = decide_notification(rep.problems, _load_state(db), now)
    if kind and notify and not sender("AfD-Monitor", format_message(kind, rep)):
        return rep          # Senden gescheitert: Zustand NICHT fortschreiben -> naechster Lauf versucht es erneut
    _save_state(db, new_state)
    return rep


if __name__ == "__main__":
    import argparse
    from app.db import SessionLocal
    ap = argparse.ArgumentParser(description="Quellen-Gesundheit pruefen und bei Aenderung melden")
    ap.add_argument("--no-notify", action="store_true", help="nur ausgeben, nichts senden")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    with SessionLocal() as s:
        r = run_check(s, notify=not a.no_notify)
    for st in r.stages:
        print(f"{st.status:8} {st.label:28} {st.detail}")
    bad = [c for c in r.channels if c.status in (WARN, STALE)]
    print(f"\nKanaele: {len(r.channels)} geprueft, {len(bad)} auffaellig")
    for c in bad[:30]:
        print(f"  {c.status:6} {c.kind}:{c.handle}  ({c.detail}){'  [Pipeline]' if c.cause else ''}")

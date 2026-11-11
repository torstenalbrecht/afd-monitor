"""Kanal-Aufraeumen: Quellen, die seit 14 Tagen still, verstummt oder deaktiviert sind,
werden aus der Beobachtung geloescht.

- "still" / "verstummt" kommen aus app.health (Stille am eigenen Rhythmus des Kanals).
  Kanaele, deren ganze Quelle ausgefallen ist (cause == "pipeline"), zaehlen NICHT.
- "deaktiviert" = active=False in /admin/channels bzw. bei YouTube.
- Die 14 Tage laufen ab dem Lauf, der den Kanal zum ersten Mal auffaellig sieht
  (Stand in app_state). Erholt sich ein Kanal oder wird er wieder aktiviert, faellt er
  aus der Liste. Der erste Lauf loescht also nie etwas.

Geloescht wird nur der Eintrag in der Kanalliste und seine Abonnentenzahlen
(channel_stats). Beitraege (posts) und Videos bleiben erhalten. Jede Loeschung wird in
app_state protokolliert und kann mit `restore` rueckgaengig gemacht werden.

    python -m app.channel_cleanup              # Lauf (Timer, taeglich)
    python -m app.channel_cleanup --dry-run    # nur anzeigen, nichts aendern
    python -m app.channel_cleanup list         # vorgemerkte Kanaele mit Loeschdatum
    python -m app.channel_cleanup restore telegram:kanalname
"""
import argparse
import json
import logging
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

GRACE_DAYS = int(os.getenv("CHANNEL_CLEANUP_DAYS", "14"))
MAX_PER_RUN = int(os.getenv("CHANNEL_CLEANUP_MAX", "25"))   # Notbremse gegen Massenloeschung
STATE_KEY = "channel_cleanup"
KEEP_REMOVED = 1000                                         # Eintraege im Loeschprotokoll

REASON = {"warn": "still", "stale": "verstummt", "inactive": "deaktiviert"}


# ── reine Logik (ohne Datenbank, getestet) ──────────────────────────────────

def update_flags(flagged: dict, bad: dict, now: datetime, grace_days: int = GRACE_DAYS) -> tuple:
    """flagged: key -> {"since", "reason"}; bad: key -> reason (aktueller Lauf).
    Liefert (neue_flags, faellige_keys_aelteste_zuerst)."""
    out = {}
    for key, reason in bad.items():
        prev = flagged.get(key)
        out[key] = {"since": prev["since"] if prev else now.isoformat(), "reason": reason}
    limit = now - timedelta(days=grace_days)
    due = sorted((k for k, v in out.items() if datetime.fromisoformat(v["since"]) <= limit),
                 key=lambda k: out[k]["since"])
    return out, due


def due_date(entry: dict, grace_days: int = GRACE_DAYS) -> datetime:
    return datetime.fromisoformat(entry["since"]) + timedelta(days=grace_days)


# ── Zustand ─────────────────────────────────────────────────────────────────

def _load(db: Session) -> dict:
    from app.models import AppState
    row = db.get(AppState, STATE_KEY)
    try:
        v = json.loads(row.value) if row and row.value else {}
    except ValueError:
        v = {}
    v.setdefault("flagged", {})
    v.setdefault("removed", [])
    return v


def _save(db: Session, state: dict) -> None:
    from app.models import AppState
    state["removed"] = state["removed"][-KEEP_REMOVED:]
    payload = json.dumps(state, ensure_ascii=False)
    row = db.get(AppState, STATE_KEY)
    now = datetime.now(timezone.utc)
    if row:
        row.value, row.updated_at = payload, now
    else:
        db.add(AppState(key=STATE_KEY, value=payload, updated_at=now))


# ── Bestandsaufnahme ────────────────────────────────────────────────────────

def _candidates(db: Session, now: datetime) -> tuple:
    """Liefert (bad: key -> reason, objs: key -> ORM-Objekt)."""
    from app import health
    from app.models import MonitoredChannel, YoutubeChannel

    rep = health.build_report(db, now)
    monitored = {f"{c.kind}:{c.handle}": c for c in db.scalars(select(MonitoredChannel))}
    youtube = list(db.scalars(select(YoutubeChannel)))
    yt_by_label = {}
    for c in youtube:
        yt_by_label.setdefault(c.channel_name or c.channel_id, []).append(c)

    bad, objs = {}, {}
    for ch in rep.channels:
        if ch.status not in (health.WARN, health.STALE) or ch.cause:
            continue
        if ch.kind == "youtube":
            hits = yt_by_label.get(ch.handle, [])
            if len(hits) != 1:          # Name nicht eindeutig -> lieber nichts tun
                continue
            key, obj = f"youtube:{hits[0].channel_id}", hits[0]
        else:
            key = f"{ch.kind}:{ch.handle}"
            obj = monitored.get(key)
            if obj is None:
                continue
        bad[key], objs[key] = REASON[ch.status], obj

    for key, c in monitored.items():
        if not c.active:
            bad[key], objs[key] = REASON["inactive"], c
    for c in youtube:
        if not c.active:
            key = f"youtube:{c.channel_id}"
            bad[key], objs[key] = REASON["inactive"], c
    return bad, objs, rep


def _snapshot(key: str, obj, reason: str, since: str, now: datetime) -> dict:
    kind = key.split(":", 1)[0]
    d = {"key": key, "kind": kind, "reason": reason, "flagged_since": since,
         "removed_at": now.isoformat(), "bundesland": obj.bundesland, "note": obj.note,
         "added_at": obj.added_at.isoformat() if obj.added_at else None}
    if kind == "youtube":
        d.update(channel_id=obj.channel_id, channel_name=obj.channel_name,
                 person_id=str(obj.person_id) if obj.person_id else None)
    else:
        d.update(handle=obj.handle, category=getattr(obj, "category", None))
    return d


def _delete(db: Session, obj) -> None:
    from app.models import ChannelStat, MonitoredChannel
    if isinstance(obj, MonitoredChannel):
        db.execute(delete(ChannelStat).where(ChannelStat.channel_id == obj.id))
    db.delete(obj)


# ── Lauf ────────────────────────────────────────────────────────────────────

def run(db: Session, now: datetime | None = None, dry_run: bool = False, notify: bool = True) -> dict:
    now = now or datetime.now(timezone.utc)
    state = _load(db)
    bad, objs, _ = _candidates(db, now)
    flagged, due = update_flags(state["flagged"], bad, now)

    new = sorted(set(flagged) - set(state["flagged"]))
    recovered = sorted(set(state["flagged"]) - set(flagged))
    skipped = due[MAX_PER_RUN:]
    due = due[:MAX_PER_RUN]

    removed = []
    for key in due:
        snap = _snapshot(key, objs[key], flagged[key]["reason"], flagged[key]["since"], now)
        if not dry_run:
            _delete(db, objs[key])
            state["removed"].append(snap)
            flagged.pop(key, None)
        removed.append(snap)

    result = {"neu_vorgemerkt": new, "erholt": recovered, "geloescht": [r["key"] for r in removed],
              "verschoben": skipped, "vorgemerkt": len(flagged)}
    if dry_run:
        db.rollback()
        return result

    state["flagged"] = flagged
    _save(db, state)
    db.commit()
    logger.info("Kanal-Aufraeumen: %s", result)

    if notify and (removed or skipped):
        lines = [f"{len(removed)} Kanäle gelöscht (seit {GRACE_DAYS} Tagen still, verstummt oder deaktiviert):"]
        lines += [f"- {r['key']} ({r['reason']})" for r in removed[:20]]
        if skipped:
            lines.append(f"{len(skipped)} weitere fällig, Notbremse {MAX_PER_RUN}/Lauf – folgen morgen.")
        lines.append("Beiträge bleiben erhalten. Rückgängig: python -m app.channel_cleanup restore <art:name>")
        try:
            from app import notify as _n
            _n.send("AfD-Monitor", "\n".join(lines)[:1500])
        except Exception:
            logger.exception("Benachrichtigung fehlgeschlagen")
    return result


def restore(db: Session, key: str) -> bool:
    """Zuletzt geloeschten Eintrag mit diesem Schluessel wieder anlegen (aktiv)."""
    from app.models import MonitoredChannel, YoutubeChannel
    import uuid
    state = _load(db)
    snap = next((r for r in reversed(state["removed"]) if r["key"] == key), None)
    if not snap:
        return False
    added = datetime.fromisoformat(snap["added_at"]) if snap.get("added_at") else datetime.now(timezone.utc)
    if snap["kind"] == "youtube":
        if db.scalar(select(YoutubeChannel).where(YoutubeChannel.channel_id == snap["channel_id"])):
            return True
        db.add(YoutubeChannel(channel_id=snap["channel_id"], channel_name=snap["channel_name"],
                              person_id=uuid.UUID(snap["person_id"]) if snap.get("person_id") else None,
                              bundesland=snap.get("bundesland"), note=snap.get("note"),
                              active=True, added_at=added))
    else:
        if db.scalar(select(MonitoredChannel).where(MonitoredChannel.kind == snap["kind"],
                                                    MonitoredChannel.handle == snap["handle"])):
            return True
        kw = {"category": snap["category"]} if snap.get("category") else {}
        db.add(MonitoredChannel(kind=snap["kind"], handle=snap["handle"], bundesland=snap.get("bundesland"),
                                note=snap.get("note"), active=True, added_at=added, **kw))
    state["flagged"].pop(key, None)
    _save(db, state)
    db.commit()
    return True


def main() -> None:
    from app.db import SessionLocal
    ap = argparse.ArgumentParser(description="Stille, verstummte und deaktivierte Kanaele nach Frist loeschen")
    ap.add_argument("cmd", nargs="?", default="run", choices=["run", "list", "restore"])
    ap.add_argument("key", nargs="?", help="bei restore: art:name, z. B. telegram:kanal oder youtube:UC…")
    ap.add_argument("--dry-run", action="store_true", help="nur anzeigen, nichts aendern")
    ap.add_argument("--no-notify", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    with SessionLocal() as db:
        if a.cmd == "list":
            st = _load(db)
            for k, v in sorted(st["flagged"].items(), key=lambda kv: kv[1]["since"]):
                print(f"{due_date(v).strftime('%d.%m.%Y')}  {v['reason']:11} {k}")
            print(f"\n{len(st['flagged'])} vorgemerkt, {len(st['removed'])} im Löschprotokoll")
        elif a.cmd == "restore":
            if not a.key:
                ap.error("restore braucht art:name")
            print("wiederhergestellt" if restore(db, a.key) else "nicht im Löschprotokoll gefunden")
        else:
            r = run(db, dry_run=a.dry_run, notify=not a.no_notify)
            for k, v in r.items():
                print(f"{k}: {v if isinstance(v, int) else (len(v), v[:20])}")


if __name__ == "__main__":
    main()

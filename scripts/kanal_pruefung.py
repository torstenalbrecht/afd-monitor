"""Pruefbericht fuer die beobachteten Kanaele: Wer gehoert zur AfD, wer ist Umfeld, wer ist nur mal geteilt worden?

Schritt 1 – Bericht erzeugen (aendert nichts):
    docker compose run --rm -v "$PWD/exports:/out" app python3 scripts/kanal_pruefung.py bericht --out /out

    Je Kanal: Kategorie, passende Person (aus /persons), Abonnenten, Beitraege der letzten 30 Tage,
    wie oft und von wie vielen beobachteten Kanaelen er auf Telegram weitergeleitet wurde, Herkunft
    (Freigabe aus der Quellen-Suche, Notiz) und ein VORSCHLAG. Die Spalte "entscheidung" ist leer.

Schritt 2 – Entscheidungen eintragen: in der Spalte "entscheidung" je Zeile
    partei | umfeld | deaktivieren   (leer = nichts aendern)

Schritt 3 – uebernehmen (ohne --anwenden nur Vorschau):
    docker compose run --rm -v "$PWD/exports:/out" app python3 scripts/kanal_pruefung.py anwenden /out/kanal-pruefung-<datum>.csv [--anwenden]

    "deaktivieren" setzt den Kanal auf inaktiv; der Job channel_cleanup loescht ihn nach 14 Tagen aus der
    Liste (Beitraege bleiben im Archiv). Rueckgaengig: in /admin/channels wieder aktivieren.

Die Datei enthaelt die private Kanalliste: nur im Ordner exports/ ablegen (steht in .gitignore),
nie ins oeffentliche Repo.
"""
import argparse
import csv
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

COLUMNS = ["vorschlag", "entscheidung", "art", "kanal", "link", "kategorie", "aktiv", "bundesland", "person",
           "ebene", "abonnenten", "beitraege_30t", "letzter_beitrag", "weitergeleitet_anzahl",
           "weitergeleitet_von", "herkunft", "notiz"]
PRIO = ["PRÜFEN: kein AfD-Bezug erkennbar", "deaktivieren? (still und kaum weitergeleitet)",
        "umfeld prüfen", "partei? (Name deutet auf AfD)", "Kategorie auf partei setzen", "ok"]
ENTSCHEIDUNGEN = {"partei", "umfeld", "deaktivieren"}
AFD_NAME = re.compile(r"afd|alternative|junge.?alternative|\bja[_-]|patriot.?forum", re.I)


# ── reine Funktionen (getestet) ─────────────────────────────────────────────

def norm(h: str) -> str:
    h = (h or "").strip()
    h = re.sub(r"^https?://(www\.)?(t\.me|telegram\.me)/(s/)?", "", h, flags=re.I)
    return h.lstrip("@").strip("/").lower()


def feed_user(url: str) -> tuple:
    """RSS-Bridge/Nitter-Feed -> (art, benutzer), z. B. TikTok-Bridge oder nitter.../name/rss."""
    try:
        u = urlparse(url)
    except ValueError:
        return "", ""
    q = parse_qs(u.query)
    if (q.get("bridge") or [""])[0].lower() == "tiktok":
        return "tiktok", norm((q.get("username") or [""])[0])
    m = re.match(r"^/([^/]+)/rss/?$", u.path or "")
    if m and "nitter" in (u.netloc or "").lower():
        return "x", norm(m.group(1))
    return "", ""


def link_for(kind: str, handle: str) -> str:
    if kind == "telegram":
        return f"https://t.me/{norm(handle)}"
    if kind == "youtube":
        return f"https://www.youtube.com/channel/{handle}"
    return handle if handle.startswith("http") else ""


def vorschlag(r: dict) -> str:
    if r["person"]:
        return "Kategorie auf partei setzen" if r["kategorie"] not in ("partei", "") else "ok"
    if AFD_NAME.search(r["kanal"] or ""):
        return "partei? (Name deutet auf AfD)" if r["kategorie"] != "partei" else "ok"
    if r["kategorie"] == "umfeld":
        return "umfeld prüfen"
    still = r["beitraege_30t"] in (0, "0")
    kaum = (r["weitergeleitet_anzahl"] or 0) < 3
    if still and kaum:
        return "deaktivieren? (still und kaum weitergeleitet)"
    return "PRÜFEN: kein AfD-Bezug erkennbar"


def read_decisions(path: Path) -> list:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f, delimiter=";"))
    out, bad = [], []
    for r in rows:
        e = (r.get("entscheidung") or "").strip().lower()
        if not e:
            continue
        (out if e in ENTSCHEIDUNGEN else bad).append((r.get("art", ""), r.get("kanal", ""), e))
    if bad:
        raise SystemExit("Unbekannte Entscheidung(en): " + ", ".join(f"{k} → {e}" for _, k, e in bad[:10])
                         + " – erlaubt: partei, umfeld, deaktivieren")
    return out


# ── Bericht ─────────────────────────────────────────────────────────────────

def bericht(out: Path, mit_inaktiven: bool) -> Path:
    from sqlalchemy import func, select
    from app.db import SessionLocal
    from app.models import AppState, CandidateSource, ChannelStat, MonitoredChannel, Person, Post, YoutubeChannel

    since = datetime.now(timezone.utc) - timedelta(days=30)
    rows = []
    with SessionLocal() as db:
        persons = list(db.scalars(select(Person).where(Person.active.is_(True))))
        by = {"telegram": {}, "tiktok": {}, "x": {}}
        for p in persons:
            for k, v in (("telegram", p.telegram_handle), ("tiktok", p.tiktok_handle), ("x", p.twitter_handle)):
                if v:
                    by[k][norm(v)] = p
        pid = {p.id: p for p in persons}

        posts = {(s, c): (n, last) for s, c, n, last in db.execute(
            select(Post.source, Post.channel_or_account, func.count(Post.id), func.max(Post.published_at))
            .where(Post.published_at >= since).group_by(Post.source, Post.channel_or_account))}
        last_all = {(s, c): last for s, c, last in db.execute(
            select(Post.source, Post.channel_or_account, func.max(Post.published_at))
            .group_by(Post.source, Post.channel_or_account))}
        subs = {}
        for cid, cnt, at in db.execute(select(ChannelStat.channel_id, ChannelStat.subscriber_count,
                                              ChannelStat.recorded_at).order_by(ChannelStat.recorded_at)):
            subs[cid] = cnt
        row = db.get(AppState, "discovery:tg_forwards")
        fwd = json.loads(row.value) if row and row.value else {}
        cands = {c.id: c for c in db.scalars(select(CandidateSource))}

        q = select(MonitoredChannel)
        if not mit_inaktiven:
            q = q.where(MonitoredChannel.active.is_(True))
        for c in db.scalars(q):
            person = None
            if c.kind in ("telegram", "tiktok"):
                person = by[c.kind].get(norm(c.handle))
            elif c.kind == "rss":
                art, user = feed_user(c.handle)
                person = by.get(art, {}).get(user) if art else None
            key = (c.kind, c.handle)
            n30, _ = posts.get(key, (0, None))
            last = last_all.get(key)
            f = fwd.get(norm(c.handle), {}) if c.kind == "telegram" else {}
            cand = cands.get(c.added_from_candidate_id) if c.added_from_candidate_id else None
            r = {
                "art": c.kind, "kanal": c.handle, "link": link_for(c.kind, c.handle),
                "kategorie": getattr(c, "category", "") or "", "aktiv": "ja" if c.active else "nein",
                "bundesland": c.bundesland or "", "person": person.name if person else "",
                "ebene": (person.party_level or "") if person else "",
                "abonnenten": subs.get(c.id, ""),
                "beitraege_30t": n30 if c.kind in ("telegram", "tiktok") else (n30 or "?"),
                "letzter_beitrag": last.date().isoformat() if last else "",
                "weitergeleitet_anzahl": f.get("n", 0),
                "weitergeleitet_von": ", ".join(sorted(f.get("src", []))[:6]),
                "herkunft": (f"Quellen-Suche ({cand.kind}): {cand.reason[:160]}" if cand else "von Hand / Startliste"),
                "notiz": (c.note or "")[:200], "entscheidung": "",
            }
            r["vorschlag"] = vorschlag(r)
            rows.append(r)

        for y in db.scalars(select(YoutubeChannel) if mit_inaktiven
                            else select(YoutubeChannel).where(YoutubeChannel.active.is_(True))):
            person = pid.get(y.person_id)
            r = {"art": "youtube", "kanal": y.channel_name or y.channel_id, "link": link_for("youtube", y.channel_id),
                 "kategorie": "", "aktiv": "ja" if y.active else "nein", "bundesland": y.bundesland or "",
                 "person": person.name if person else "", "ebene": (person.party_level or "") if person else "",
                 "abonnenten": "", "beitraege_30t": "", "letzter_beitrag": "", "weitergeleitet_anzahl": 0,
                 "weitergeleitet_von": "", "herkunft": "YouTube-Liste", "notiz": (y.note or "")[:200],
                 "entscheidung": ""}
            r["vorschlag"] = vorschlag(r)
            r["kanal_id"] = y.channel_id
            rows.append(r)

    rows.sort(key=lambda r: (PRIO.index(r["vorschlag"]) if r["vorschlag"] in PRIO else 9, r["art"], r["kanal"].lower()))
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"kanal-pruefung-{date.today().isoformat()}.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS + ["kanal_id"], delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    counts = {}
    for r in rows:
        counts[r["vorschlag"]] = counts.get(r["vorschlag"], 0) + 1
    print(path)
    print(f"{len(rows)} Kanäle:")
    for k in PRIO:
        if counts.get(k):
            print(f"  {counts[k]:4}  {k}")
    return path


# ── Entscheidungen uebernehmen ──────────────────────────────────────────────

def anwenden(path: Path, write: bool) -> None:
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import MonitoredChannel, YoutubeChannel

    decisions = read_decisions(path)
    with path.open(encoding="utf-8-sig", newline="") as f:
        yt_ids = {r["kanal"]: r.get("kanal_id") for r in csv.DictReader(f, delimiter=";") if r.get("art") == "youtube"}
    done, missing = [], []
    with SessionLocal() as db:
        for art, kanal, e in decisions:
            if art == "youtube":
                y = db.scalars(select(YoutubeChannel).where(
                    YoutubeChannel.channel_id == (yt_ids.get(kanal) or kanal))).first()
                if not y:
                    missing.append(kanal); continue
                if e == "deaktivieren" and y.active:
                    done.append(f"youtube {kanal}: deaktiviert"); y.active = False
                elif e != "deaktivieren":
                    done.append(f"youtube {kanal}: {e} – für YouTube gibt es keine Kategorie, übersprungen")
                continue
            c = db.scalars(select(MonitoredChannel).where(MonitoredChannel.kind == art,
                                                          MonitoredChannel.handle == kanal)).first()
            if not c:
                missing.append(f"{art} {kanal}"); continue
            if e == "deaktivieren":
                if c.active:
                    c.active = False; done.append(f"{art} {kanal}: deaktiviert")
            elif getattr(c, "category", None) != e:
                done.append(f"{art} {kanal}: Kategorie {c.category} → {e}"); c.category = e
                if not c.active:
                    c.active = True; done[-1] += ", wieder aktiv"
        if write:
            db.commit()
        else:
            db.rollback()
    print("GESPEICHERT" if write else "VORSCHAU (nichts gespeichert, mit --anwenden speichern)")
    print(f"{len(decisions)} Entscheidungen · {len(done)} Änderungen · {len(missing)} nicht gefunden")
    for d in done:
        print("  " + d)
    for m in missing:
        print("  ? nicht gefunden: " + m)


def main() -> None:
    ap = argparse.ArgumentParser(description="Pruefbericht fuer beobachtete Kanaele")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bericht"); b.add_argument("--out", default="exports", type=Path)
    b.add_argument("--mit-inaktiven", action="store_true")
    a = sub.add_parser("anwenden"); a.add_argument("csv", type=Path); a.add_argument("--anwenden", action="store_true")
    args = ap.parse_args()
    if args.cmd == "bericht":
        bericht(args.out, args.mit_inaktiven)
    else:
        anwenden(args.csv, args.anwenden)


if __name__ == "__main__":
    main()

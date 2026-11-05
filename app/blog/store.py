"""Blog unter afd-monitor.de/blog: Beitraege in der Datenbank (Tabelle blog_posts).

- Der Blog-Agent schreibt ueber den Publisher "monitor" (BLOG_PUBLISHER=monitor) hierher.
- Eigene Texte (Markdown mit Front Matter wie im alten Blog) lassen sich importieren:
      python -m app.blog.store import docs/blog/              # Ordner oder einzelne .md-Dateien
      python -m app.blog.store import ~/blog/posts --tag afd-monitor --publish
"""
import argparse
import logging
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import BlogPost

logger = logging.getLogger(__name__)

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,150}$")
KIND_LABEL = {"tagesbericht": "Tagesbericht", "wochenbericht": "Wochenbericht", "satire": "Satire", "beitrag": "Beitrag"}
PAGE_SIZE = 20


def clean_slug(value: str) -> Optional[str]:
    s = (value or "").strip().lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:150]
    return s if SLUG_RE.match(s) else None


def tag_list(tags: str) -> list:
    return [t.strip() for t in (tags or "").split(",") if t.strip()]


def upsert(db: Session, *, slug: str, title: str, body_md: str, day: date, excerpt: str = "",
           kind: str = "tagesbericht", tags=(), status: str = "draft") -> BlogPost:
    """Legt einen Beitrag an oder ersetzt ihn (gleicher Slug). Ein schon veroeffentlichter Beitrag
    wird nie durch einen Entwurf zurueckgestuft."""
    slug = clean_slug(slug)
    if not slug:
        raise ValueError("ungueltiger Slug")
    now = datetime.now(timezone.utc)
    row = db.scalars(select(BlogPost).where(BlogPost.slug == slug)).first()
    if row is None:
        row = BlogPost(slug=slug, created_at=now)
        db.add(row)
    elif row.status == "published" and status != "published":
        status = "published"
    row.title, row.excerpt, row.body_md, row.day = title.strip()[:300], (excerpt or "").strip(), body_md, day
    row.kind = kind if kind in KIND_LABEL else "beitrag"
    row.tags = ",".join(dict.fromkeys(t for t in tags if t))[:300]
    row.updated_at = now
    if status == "published" and row.status != "published":
        row.published_at = now
    row.status = status
    db.commit()
    return row


def published(db: Session, page: int = 1, tag: str = "", kind: str = "") -> tuple:
    q = select(BlogPost).where(BlogPost.status == "published")
    if kind in KIND_LABEL:
        q = q.where(BlogPost.kind == kind)
    if tag:
        q = q.where(func.lower(BlogPost.tags).contains(tag.lower()))
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = list(db.scalars(q.order_by(BlogPost.day.desc(), BlogPost.published_at.desc())
                           .offset((max(page, 1) - 1) * PAGE_SIZE).limit(PAGE_SIZE)))
    return rows, total


def by_slug(db: Session, slug: str, include_drafts: bool = False) -> Optional[BlogPost]:
    q = select(BlogPost).where(BlogPost.slug == slug)
    if not include_drafts:
        q = q.where(BlogPost.status == "published")
    return db.scalars(q).first()


# ── Import aus Markdown-Dateien (Front Matter wie build.py: title, date, tags, excerpt) ──────────────

def parse_front_matter(text: str) -> tuple:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", text, re.S)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    if "tags" in meta:
        meta["tags"] = [t.strip().strip('"\'') for t in meta["tags"].strip("[]").split(",") if t.strip()]
    return meta, m.group(2)


def import_file(db: Session, path: Path, require_tag: str = "", publish: bool = False) -> Optional[BlogPost]:
    meta, body = parse_front_matter(path.read_text(encoding="utf-8"))
    tags = meta.get("tags") or []
    if require_tag and require_tag.lower() not in [t.lower() for t in tags]:
        return None
    try:
        day = date.fromisoformat(str(meta.get("date", ""))[:10])
    except ValueError:
        m = re.match(r"(\d{4}-\d{2}-\d{2})", path.stem)
        day = date.fromisoformat(m.group(1)) if m else date.today()
    kind = "satire" if "satire" in [t.lower() for t in tags] else (
        "tagesbericht" if path.stem.endswith("tagesbericht") else "beitrag")
    return upsert(db, slug=path.stem, title=meta.get("title") or path.stem, body_md=body.strip(), day=day,
                  excerpt=meta.get("excerpt", ""), kind=kind, tags=tags,
                  status="published" if publish else "draft")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Blog-Beitraege verwalten")
    sub = ap.add_subparsers(dest="cmd", required=True)
    imp = sub.add_parser("import", help="Markdown-Dateien (mit Front Matter) uebernehmen")
    imp.add_argument("paths", nargs="+")
    imp.add_argument("--tag", default="", help="nur Dateien mit diesem Tag, z. B. afd-monitor")
    imp.add_argument("--publish", action="store_true", help="sofort veroeffentlichen (sonst Entwurf)")
    a = ap.parse_args(argv)
    from app.db import SessionLocal
    files = []
    for p in map(Path, a.paths):
        files += sorted(p.glob("*.md")) if p.is_dir() else [p]
    n = 0
    with SessionLocal() as db:
        for f in files:
            if f.name.startswith("_"):
                continue
            row = import_file(db, f, a.tag, a.publish)
            if row:
                n += 1
                print(f"{row.status:9} {row.day}  /blog/{row.slug}")
    print(f"{n} Beitraege uebernommen.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

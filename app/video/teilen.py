"""Nicht-oeffentliche Videoseiten zum Weitergeben, z. B. an eine Band vor der Veroeffentlichung.

Eine Freigabe ist ein Ordner  <VIDEO_OUTPUT_DIR>/teilen/<schluessel>/  mit einem oder mehreren MP4
und einer meta.json (Titel, Text). Die Adresse  https://afd-monitor.de/teilen/<schluessel>  ist nirgends
verlinkt, steht nicht in der Sitemap und schickt "noindex" an Suchmaschinen. Wer den Link hat, kann
die Videos ansehen und herunterladen. Loeschen = Freigabe weg, Link tot.

    python -m app.video.teilen add /app/data/videos/a.mp4 /app/data/videos/b.mp4 --titel "..." --text "..."
    python -m app.video.teilen list
    python -m app.video.teilen remove <schluessel>
"""
import argparse
import html
import json
import re
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse

from app.config import get_settings

router = APIRouter()
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,120}\.mp4$")
HEADERS = {"X-Robots-Tag": "noindex, nofollow, noarchive", "Referrer-Policy": "no-referrer",
           "Cache-Control": "private, max-age=300"}


def share_root() -> Path:
    return Path(get_settings().video_output_dir) / "teilen"


def _share_dir(token: str) -> Path:
    if not _TOKEN.match(token):
        raise HTTPException(404)
    d = share_root() / token
    if not d.is_dir():
        raise HTTPException(404)
    return d


def _meta(d: Path) -> dict:
    try:
        return json.loads((d / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _videos(d: Path) -> list:
    m = _meta(d)
    order = [n for n in m.get("dateien", []) if (d / n).is_file()]
    rest = sorted(p.name for p in d.glob("*.mp4") if p.name not in order)
    return order + rest


@router.get("/teilen/{token}", response_class=HTMLResponse)
def share_page(token: str):
    d = _share_dir(token)
    m, vids = _meta(d), _videos(d)
    if not vids:
        raise HTTPException(404)
    e = html.escape
    items = "\n".join(
        f'<section><h2>{e(n.removesuffix(".mp4"))}</h2>'
        f'<video controls preload="metadata" playsinline src="/teilen/{token}/{e(n)}"></video>'
        f'<p><a href="/teilen/{token}/{e(n)}?download=1">Herunterladen</a> · '
        f'{(d / n).stat().st_size / 1e6:.0f} MB</p></section>' for n in vids)
    text = "".join(f"<p>{e(p)}</p>" for p in (m.get("text") or "").split("\n\n") if p.strip())
    page = f"""<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex, nofollow">
<title>{e(m.get("titel") or "Video-Vorschau")} – AfD-Monitor</title>
<link rel="stylesheet" href="/static/style.css"><style>
.share{{max-width:760px;margin:0 auto;padding:1.5rem 1rem 3rem}}
.share video{{width:100%;max-height:80vh;background:#000;border-radius:10px}}
.share section{{margin:2rem 0}} .share .hinweis{{font-size:.9rem;color:var(--muted);border:1px solid var(--border);
border-radius:8px;padding:.6rem .9rem}}</style></head><body>
<div class="header-rainbow"></div><main class="share">
<p class="hinweis">Nicht öffentliche Vorschau – bitte nicht weitergeben.</p>
<h1>{e(m.get("titel") or "Video-Vorschau")}</h1>{text}{items}
<p class="hinweis">AfD-Monitor · <a href="https://afd-monitor.de/kontakt">Kontakt</a></p>
</main></body></html>"""
    return HTMLResponse(page, headers=HEADERS)


@router.get("/teilen/{token}/{name}")
def share_file(token: str, name: str, request: Request, download: int = 0):
    d = _share_dir(token)
    if not _NAME.match(name) or not (d / name).is_file():
        raise HTTPException(404)
    path = d / name
    size = path.stat().st_size
    headers = dict(HEADERS, **{"Accept-Ranges": "bytes"})
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{name}"'
    start, end = 0, size - 1
    rng = request.headers.get("range", "")
    m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
    if m and (m.group(1) or m.group(2)):
        if m.group(1):
            start = int(m.group(1)); end = int(m.group(2)) if m.group(2) else size - 1
        else:
            start = max(0, size - int(m.group(2)))
        end = min(end, size - 1)
        if start > end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    else:
        status = 200
    headers["Content-Length"] = str(end - start + 1)

    def chunks():
        with path.open("rb") as f:
            f.seek(start); left = end - start + 1
            while left > 0:
                b = f.read(min(1 << 20, left))
                if not b:
                    break
                left -= len(b)
                yield b

    return StreamingResponse(chunks(), status_code=status, media_type="video/mp4", headers=headers)


# ── Kommandozeile ───────────────────────────────────────────────────────────

def add(files: list, titel: str = "", text: str = "") -> str:
    token = secrets.token_urlsafe(24)
    d = share_root() / token
    d.mkdir(parents=True)
    names = []
    for f in files:
        src = Path(f)
        name = re.sub(r"[^A-Za-z0-9._-]", "-", src.name)
        if not name.lower().endswith(".mp4"):
            raise SystemExit(f"Nur MP4: {src}")
        shutil.copy2(src, d / name)
        names.append(name)
    (d / "meta.json").write_text(json.dumps({"titel": titel, "text": text, "dateien": names,
                                             "angelegt": datetime.now(timezone.utc).isoformat()},
                                            ensure_ascii=False, indent=1), encoding="utf-8")
    return token


def main() -> None:
    ap = argparse.ArgumentParser(description="Nicht-oeffentliche Videoseiten verwalten")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add"); a.add_argument("dateien", nargs="+"); a.add_argument("--titel", default="")
    a.add_argument("--text", default="")
    sub.add_parser("list")
    r = sub.add_parser("remove"); r.add_argument("schluessel")
    args = ap.parse_args()
    base = "https://afd-monitor.de/teilen/"
    if args.cmd == "add":
        print(base + add(args.dateien, args.titel, args.text))
    elif args.cmd == "list":
        root = share_root()
        for d in sorted(root.iterdir()) if root.is_dir() else []:
            m = _meta(d)
            print(f"{base}{d.name}  {m.get('titel', '')}  ({len(_videos(d))} Videos, {m.get('angelegt', '')[:10]})")
    elif args.cmd == "remove":
        if not _TOKEN.match(args.schluessel) or not (share_root() / args.schluessel).is_dir():
            raise SystemExit("Freigabe nicht gefunden")
        shutil.rmtree(share_root() / args.schluessel)
        print("gelöscht")


if __name__ == "__main__":
    main()

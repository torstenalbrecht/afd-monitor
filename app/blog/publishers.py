"""Veroeffentlichung fuer den statischen Blog (build.py: posts/<slug>.md mit einfachem Front Matter).

Das Front-Matter-Format ist das von build.py: `key: value` je Zeile, Tags als `[a, b]`, Werte OHNE Anfuehrungszeichen
(build.py entfernt sie bei Titel/Excerpt nicht). Der Pflicht-Tag ist "afd-monitor". build.py kennt kein `draft`;
ein Entwurf ist deshalb entweder eine Datei in posts/_drafts/ (wird nicht gebaut) oder ein GitLab-Merge-Request.
"""
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from urllib.parse import quote

import httpx

from app.config import get_settings

REQUIRED_TAG = "afd-monitor"


KIND_LABEL = {"tagesbericht": "Tagesbericht", "wochenbericht": "Wochenbericht", "satire": "Satire"}


def slug(day: date, kind: str = "tagesbericht") -> str:
    return f"{day.isoformat()}-afd-monitor-{kind}"


def _slug(post: dict) -> str:
    return slug(post["day"], post.get("kind", "tagesbericht"))


def _label(post: dict) -> str:
    return KIND_LABEL.get(post.get("kind", "tagesbericht"), "Beitrag")


def _line(text: str) -> str:
    """Einzeiliger, HTML-freier Wert fuer das Front Matter (build.py setzt Titel/Excerpt ungeprueft in HTML ein)."""
    return re.sub(r"\s+", " ", re.sub(r"[<>]", "", text)).strip()


def tags(extra=()) -> list:
    out = [t.strip() for t in get_settings().blog_tags.split(",") if t.strip()]
    if REQUIRED_TAG not in [t.lower() for t in out]:
        out.insert(0, REQUIRED_TAG)
    for t in extra:
        if t.lower() not in [x.lower() for x in out]:
            out.append(t)
    return out


def render_markdown(post: dict) -> str:
    return (
        "---\n"
        f"title: {_line(post['title'])}\n"
        f"date: {post['day'].isoformat()}\n"
        f"tags: [{', '.join(tags(post.get('extra_tags', ())))}]\n"
        f"excerpt: {_line(post['excerpt'])}\n"
        "---\n\n"
        f"{post['body_md'].strip()}\n"
    )


def publish_file(post: dict, status: str) -> str:
    base = Path(get_settings().blog_output_dir)
    target = base if status == "published" else base / "_drafts"
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"{_slug(post)}.md"
    path.write_text(render_markdown(post), encoding="utf-8")
    return str(path)


def _build_site(repo: Path, site_name: str) -> None:
    """Baut mit dem build.py des Blogs in einen Temp-Ordner und tauscht danach die Seite aus (nginx liest `site` pro Anfrage)."""
    tmp = repo / ".site-build"
    if tmp.exists():
        shutil.rmtree(tmp)
    proc = subprocess.run([sys.executable, "build.py", "--output", str(tmp)], cwd=repo,
                          capture_output=True, text=True, timeout=180)
    if proc.returncode != 0 or not (tmp / "index.html").exists():
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(f"build.py fehlgeschlagen: {(proc.stderr or proc.stdout)[-400:]}")
    site, old = repo / site_name, repo / f".{site_name}-old"
    if old.exists():
        shutil.rmtree(old)
    if site.exists():
        site.rename(old)
    tmp.rename(site)
    shutil.rmtree(old, ignore_errors=True)


def publish_local(post: dict, status: str) -> str:
    """Direkt auf den eigenen Server: Markdown in den Blog-Checkout, build.py laufen lassen, Seite austauschen.
    Entwurf = posts/_drafts/ (nicht gebaut). Scheitert der Build, wird der neue Post wieder entfernt, damit die Seite heil bleibt."""
    s = get_settings()
    repo = Path(s.blog_repo_dir)
    if not (repo / "build.py").exists():
        raise ValueError(f"{repo}/build.py nicht gefunden (BLOG_REPO_DIR und Volume pruefen)")
    posts = repo / "posts"
    if status != "published":
        (posts / "_drafts").mkdir(parents=True, exist_ok=True)
        path = posts / "_drafts" / f"{_slug(post)}.md"
        path.write_text(render_markdown(post), encoding="utf-8")
        return str(path)
    posts.mkdir(parents=True, exist_ok=True)
    path = posts / f"{_slug(post)}.md"
    previous = path.read_text(encoding="utf-8") if path.exists() else None
    path.write_text(render_markdown(post), encoding="utf-8")
    try:
        _build_site(repo, s.blog_site_dir)
    except Exception:
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(previous, encoding="utf-8")
        raise
    base = s.blog_url.rstrip("/")
    return f"{base}/{_slug(post)}.html" if base else str(path)


class GitLabError(RuntimeError):
    pass


def _gitlab_message(r) -> str:
    """Kurze, lesbare Fehlermeldung aus der GitLab-Antwort (nie den Token ausgeben)."""
    try:
        data = r.json()
        msg = data.get("message") or data.get("error_description") or data.get("error") or data
    except Exception:
        msg = r.text
    hints = {401: "Token ungueltig oder abgelaufen",
             403: "Token darf das nicht: Scope `api` fehlt, Rolle unter Developer, oder Branch-Regel verbietet es"}
    return f"GitLab {r.status_code}: {str(msg)[:300]}" + (f" ({hints[r.status_code]})" if r.status_code in hints else "")


def _gl(method: str, path: str, **kw):
    s = get_settings()
    r = httpx.request(method, f"{s.blog_gitlab_url.rstrip('/')}/api/v4{path}", timeout=30,
                      headers={"PRIVATE-TOKEN": s.blog_gitlab_token}, **kw)
    return r


def _commit(branch: str, file_path: str, content: str, message: str, start_branch: str = "") -> dict:
    s = get_settings()
    project = quote(s.blog_gitlab_project, safe="")
    for action in ("create", "update"):
        body = {"branch": branch, "commit_message": message,
                "actions": [{"action": action, "file_path": file_path, "content": content}]}
        if start_branch:
            body["start_branch"] = start_branch
        r = _gl("POST", f"/projects/{project}/repository/commits", json=body)
        if r.status_code < 300:
            return r.json()
        if action == "create" and r.status_code == 400 and "exist" in r.text.lower():
            continue          # Datei gibt es schon (z. B. --force): als Update erneut versuchen
        raise GitLabError(_gitlab_message(r))
    raise GitLabError("Commit nicht moeglich")


def publish_gitlab(post: dict, status: str) -> str:
    s = get_settings()
    if not (s.blog_gitlab_project and s.blog_gitlab_token):
        raise ValueError("BLOG_GITLAB_PROJECT und BLOG_GITLAB_TOKEN setzen")
    file_path = f"{s.blog_posts_path.strip('/')}/{_slug(post)}.md"
    content = render_markdown(post)
    title = _line(post["title"])
    if status == "published" and not s.blog_gitlab_via_mr:
        c = _commit(s.blog_gitlab_branch, file_path, content, f"{_label(post)} {post['day']}: {title}")
        return c.get("web_url") or c["id"]
    kind = post.get("kind", "tagesbericht")
    branch = f"afd-monitor/{post['day'].isoformat()}" + ("" if kind == "tagesbericht" else f"-{kind}")
    prefix = _label(post) if status == "published" else f"Entwurf {_label(post)}"
    _commit(branch, file_path, content, f"{prefix} {post['day']}: {title}", start_branch=s.blog_gitlab_branch)
    project = quote(s.blog_gitlab_project, safe="")
    r = _gl("POST", f"/projects/{project}/merge_requests", json={
        "source_branch": branch, "target_branch": s.blog_gitlab_branch,
        "title": f"{_label(post)} {post['day']}: {title}", "remove_source_branch": True,
        "description": ("Der Beitrag ist auf dem eigenen Server schon live; dieser Merge Request haelt ihn im Repo fest. Mergen genuegt."
                        if status == "published" else
                        "Entwurf des Blog-Agenten. Pruefen, ggf. im Branch anpassen, dann mergen: "
                        "die Pipeline baut und veroeffentlicht den Beitrag.")})
    if r.status_code == 409:      # es gibt schon einen offenen MR fuer diesen Branch
        return f"{s.blog_gitlab_url.rstrip('/')}/{s.blog_gitlab_project}/-/merge_requests (offen)"
    if r.status_code >= 300:
        raise GitLabError(_gitlab_message(r))
    return r.json()["web_url"]


def publish_monitor(post: dict, status: str) -> str:
    """Tabelle blog_posts: Entwuerfe und freigegebene Berichte, nur im Admin sichtbar (kein oeffentlicher Blog)."""
    from app.blog.store import upsert
    from app.db import SessionLocal
    with SessionLocal() as db:
        row = upsert(db, slug=_slug(post), title=_line(post["title"]), body_md=post["body_md"], day=post["day"],
                     excerpt=_line(post.get("excerpt", "")), kind=post.get("kind", "tagesbericht"),
                     tags=tags(post.get("extra_tags", ())), status=status)
        slug_, final = row.slug, row.status
    url = f"{get_settings().site_url.rstrip('/')}/admin/redaktion/blog/{slug_}"
    return f"{url} (freigegeben)" if final == "published" else f"{url} (Entwurf)"


PUBLISHERS = {"monitor": publish_monitor, "local": publish_local, "file": publish_file, "gitlab": publish_gitlab}


def publish_all(names: str, post: dict, status: str):
    """Fuehrt alle Ziele aus ("local,gitlab"). Gibt (Ergebnisse, Fehler) zurueck. Scheitern ALLE Ziele, wird die Ausnahme weitergereicht;
    scheitert nur eines, bleibt das Ergebnis der anderen erhalten (sonst wuerde ein Spiegel-Fehler den schon deployten Beitrag verwerfen)."""
    wanted = [n.strip() for n in names.split(",") if n.strip()]
    unknown = [n for n in wanted if n not in PUBLISHERS]
    if unknown or not wanted:
        raise ValueError(f"Unbekannter BLOG_PUBLISHER: {names!r} (erlaubt: {', '.join(PUBLISHERS)})")
    results, errors, last = [], [], None
    for n in wanted:
        try:
            results.append(PUBLISHERS[n](post, status))
        except Exception as exc:          # noqa: BLE001 -- bewusst breit: jedes Ziel einzeln absichern
            last = exc
            errors.append(f"{n}: {str(exc)[:400]}")
    if not results and last is not None:
        raise last
    return results, errors


def publish(names: str, post: dict, status: str) -> str:
    """Wie publish_all, aber gibt nur die Kennungen zurueck und wirft bei jedem Fehler."""
    results, errors = publish_all(names, post, status)
    if errors:
        raise RuntimeError("; ".join(errors))
    return ", ".join(results)

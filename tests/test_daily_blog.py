import json
from datetime import date, datetime, timezone

import pytest

from app.blog import daily_blog as B
from app.blog import publishers as P

DAY = date(2026, 10, 13)


@pytest.fixture(autouse=True)
def _tone_sachlich(monkeypatch):
    monkeypatch.setattr(B.get_settings(), "blog_tone", "sachlich")      # Standard der App ist "bissig", die Tests pruefen es gezielt


@pytest.fixture()
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import models  # noqa: F401
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def _seed(db):
    from app import models as m
    posts = []
    for i in range(12):
        p = m.Post(source="telegram" if i % 2 else "rss", source_id=str(i), channel_or_account=f"kanal{i % 3}",
                   text=f"Beitrag {i} zur Migration", url=f"https://example.org/p/{i}",
                   published_at=datetime(2026, 10, 13, 8, i, tzinfo=timezone.utc), content_hash=f"h{i}",
                   category="umfeld" if i < 2 else None)
        db.add(p)
        posts.append(p)
    db.flush()
    db.add(m.PostReaction(post_id=posts[0].id, like_count=120, retweet_count=30, reply_count=15))
    db.add(m.DailySummary(summary_date=DAY, bundesland=None, post_count=12, summary_text="Tagesueberblick"))
    db.commit()


def test_collect_facts_counts_and_links(db):
    _seed(db)
    f = B.collect_facts(db, DAY)
    assert f["beitraege_gesamt"] == 12 and f["umfeld_beitraege"] == 2
    assert f["resonanz"][0]["likes"] == 120 and f["resonanz"][0]["link"] == "https://example.org/p/0"
    assert "antwort_schaetzung" not in f      # keine Stichprobe -> nichts behaupten
    assert "https://example.org/p/0" in f["links"]


def test_validate_flags_invented_numbers_links_and_judgements():
    facts = {"beitraege_gesamt": 12, "links": ["https://afd-monitor.de"]}
    ok = {"title": "Tagesbericht", "body_md": ("Heute waren es 12 Beitraege. " * 40)}
    assert B.validate(ok, facts) == []
    bad = {"title": "t", "body_md": ("Es waren 99 Beitraege, siehe https://boese.example/x. Das ist rechtsextrem. " * 10)}
    probs = " | ".join(B.validate(bad, facts))
    assert "99" in probs and "Fremder Link" in probs and "rechtsextrem" in probs


def test_validate_allows_judgement_when_in_facts():
    facts = {"zusammenfassung": "Der Verfassungsschutz stuft X als rechtsextrem ein.", "links": []}
    post = {"title": "t", "body_md": ("Laut Verfassungsschutz gilt X als rechtsextrem. " * 20)}
    assert not any("rechtsextrem" in p for p in B.validate(post, facts))


def _fake_llm(monkeypatch, payload):
    monkeypatch.setattr(B, "submit_and_wait", lambda reqs: {"blog": payload})


def test_run_dry_run_and_draft_by_default(db, monkeypatch, tmp_path):
    _seed(db)
    s = B.get_settings()
    monkeypatch.setattr(s, "blog_publisher", "file")
    monkeypatch.setattr(s, "blog_auto_publish", True)
    monkeypatch.setattr(s, "blog_output_dir", str(tmp_path))
    body = "## Lage\n\nAm Tag erschienen 12 Beitraege. " + "Das ist ein ausfuehrlicher Absatz. " * 25
    _fake_llm(monkeypatch, json.dumps({"title": "Tagesbericht 13.10.", "excerpt": "Kurz.", "body_md": body}))
    dry = B.run(db, DAY, dry_run=True)
    assert dry["status"] == "draft" and not list(tmp_path.iterdir())   # Trockenlauf schreibt nichts
    res = B.run(db, DAY)
    assert res["status"] == "draft"                                    # immer nur Entwurf, auch mit BLOG_AUTO_PUBLISH
    text = next(tmp_path.rglob(f"{DAY}-afd-monitor-tagesbericht.md")).read_text()
    assert text.startswith("---\ntitle: Tagesbericht 13.10.\n") and "tags: [afd-monitor]" in text and "Art. 50" not in text
    assert B.run(db, DAY)["status"] == "uebersprungen"                       # nur ein Beitrag pro Tag


def test_problems_force_draft_even_with_auto_publish(db, monkeypatch, tmp_path):
    _seed(db)
    s = B.get_settings()
    monkeypatch.setattr(s, "blog_publisher", "file")
    monkeypatch.setattr(s, "blog_auto_publish", True)
    monkeypatch.setattr(s, "blog_output_dir", str(tmp_path))
    body = "Es gab 4711 Beitraege. " + "Text. " * 200
    _fake_llm(monkeypatch, json.dumps({"title": "T", "excerpt": "E", "body_md": body}))
    res = B.run(db, DAY)
    assert res["status"] == "draft" and res["probleme"]
    drafts = tmp_path / "_drafts"
    assert [f.name for f in tmp_path.iterdir()] == ["_drafts"] and len(list(drafts.iterdir())) == 1


def test_unusable_model_output_is_not_published(db, monkeypatch):
    _seed(db)
    monkeypatch.setattr(B.get_settings(), "blog_publisher", "file")
    _fake_llm(monkeypatch, "kein json")
    assert B.run(db, DAY)["status"] == "fehler"


def test_publisher_off_by_default(db):
    assert B.run(db, DAY)["status"] == "aus"


def test_front_matter_matches_build_py_and_requires_tag(monkeypatch):
    monkeypatch.setattr(P.get_settings(), "blog_tags", "Tagesbericht")
    md = P.render_markdown({"title": "Titel: mit <b>Doppelpunkt</b>\nzweite Zeile", "excerpt": "A & B",
                            "body_md": "## Text", "day": DAY})
    head = md.split("---")[1]
    assert "title: Titel: mit bDoppelpunkt/b zweite Zeile" in head       # einzeilig, ohne < >
    assert "tags: [afd-monitor, Tagesbericht]" in head                    # Pflicht-Tag wird ergaenzt
    assert "date: 2026-10-13" in head and "excerpt: A & B" in head and '"' not in head


def test_validate_rejects_raw_html_images_and_bad_link_targets():
    facts = {"beitraege_gesamt": 12, "links": ["https://afd-monitor.de"]}
    pad = "Zwoelf Beitraege am Tag. " * 40
    for bad in ("<script>alert(1)</script>", "![x](https://afd-monitor.de/a.png)", "[x](javascript:alert)", "<img src=x>"):
        assert B.validate({"title": "t", "body_md": pad + bad}, facts), bad
    assert B.validate({"title": "t", "body_md": pad + "[ok](https://afd-monitor.de)"}, facts) == []


def test_gitlab_draft_creates_branch_commit_and_merge_request(monkeypatch):
    s = P.get_settings()
    monkeypatch.setattr(s, "blog_gitlab_project", "toddi/blog")
    monkeypatch.setattr(s, "blog_gitlab_token", "tok")
    calls = []

    class R:
        status_code = 201
        text = ""
        def __init__(self, url): self.url = url
        def json(self): return {"web_url": "https://gitlab.com/toddi/blog/-/merge_requests/7"} if "merge_requests" in self.url else {"id": "abc"}
        def raise_for_status(self): pass

    def fake(method, url, **kw):
        calls.append((method, url, kw))
        return R(url)
    monkeypatch.setattr(P.httpx, "request", fake)
    post = {"title": "T", "excerpt": "E", "body_md": "x", "day": DAY}
    link = P.publish("gitlab", post, "draft")
    assert link.endswith("/merge_requests/7")
    commit = calls[0][2]["json"]
    assert commit["branch"] == "afd-monitor/2026-10-13" and commit["start_branch"] == "main"
    assert commit["actions"][0]["file_path"] == "posts/2026-10-13-afd-monitor-tagesbericht.md"
    assert "toddi%2Fblog" in calls[0][1] and calls[0][2]["headers"]["PRIVATE-TOKEN"] == "tok"
    calls.clear()
    P.publish("gitlab", post, "published")
    assert calls[0][2]["json"]["branch"] == "main" and len(calls) == 1     # direkt auf main, kein MR


def test_gitlab_requires_credentials(monkeypatch):
    monkeypatch.setattr(P.get_settings(), "blog_gitlab_token", "")
    with pytest.raises(ValueError):
        P.publish("gitlab", {"title": "t", "excerpt": "e", "body_md": "b", "day": DAY}, "draft")


def test_unknown_publisher_rejected():
    with pytest.raises(ValueError):
        P.publish("nope", {}, "draft")


def _fake_repo(tmp_path, ok=True):
    repo = tmp_path / "blog"
    (repo / "posts").mkdir(parents=True)
    (repo / "site").mkdir()
    (repo / "site" / "alt.html").write_text("alt")
    script = (
        "import argparse, sys\n"
        "from pathlib import Path\n"
        "ap = argparse.ArgumentParser(); ap.add_argument('--output'); a = ap.parse_args()\n"
        + ("" if ok else "sys.exit('kaputt')\n") +
        "out = Path(a.output); out.mkdir(parents=True)\n"
        "(out / 'index.html').write_text('index')\n"
        "for f in Path('posts').glob('*.md'): (out / (f.stem + '.html')).write_text(f.read_text())\n"
    )
    (repo / "build.py").write_text(script)
    return repo


def _local_settings(monkeypatch, repo):
    s = P.get_settings()
    monkeypatch.setattr(s, "blog_repo_dir", str(repo))
    monkeypatch.setattr(s, "blog_site_dir", "site")
    monkeypatch.setattr(s, "blog_url", "https://blog.example.org")
    return s


POST = {"title": "T", "excerpt": "E", "body_md": "## x", "day": DAY}


def test_local_publish_builds_and_swaps_site(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    _local_settings(monkeypatch, repo)
    link = P.publish("local", POST, "published")
    assert link == "https://blog.example.org/2026-10-13-afd-monitor-tagesbericht.html"
    assert (repo / "site" / "2026-10-13-afd-monitor-tagesbericht.html").exists()
    assert not (repo / "site" / "alt.html").exists()                       # Seite wurde ersetzt
    assert not (repo / ".site-build").exists() and not (repo / ".site-old").exists()


def test_local_draft_goes_to_drafts_and_does_not_build(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    _local_settings(monkeypatch, repo)
    path = P.publish("local", POST, "draft")
    assert "_drafts" in path and (repo / "site" / "alt.html").exists()
    assert not list((repo / "posts").glob("*.md"))


def test_local_build_failure_rolls_back_post_and_keeps_site(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path, ok=False)
    _local_settings(monkeypatch, repo)
    with pytest.raises(RuntimeError):
        P.publish("local", POST, "published")
    assert not list((repo / "posts").glob("*.md"))
    assert (repo / "site" / "alt.html").exists() and not (repo / ".site-build").exists()


def test_local_needs_build_py(tmp_path, monkeypatch):
    _local_settings(monkeypatch, tmp_path)
    with pytest.raises(ValueError):
        P.publish("local", POST, "draft")


def test_multiple_publishers_run_in_order(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    _local_settings(monkeypatch, repo)
    calls = []
    monkeypatch.setitem(P.PUBLISHERS, "gitlab", lambda post, status: calls.append(status) or "mr-link")
    out = P.publish("local, gitlab", POST, "draft")
    assert out.endswith("2026-10-13-afd-monitor-tagesbericht.md, mr-link") and calls == ["draft"]
    with pytest.raises(ValueError):
        P.publish("local,nope", POST, "draft")


def test_bissig_requires_labeled_commentary_and_keeps_fact_rules(monkeypatch):
    monkeypatch.setattr(B.get_settings(), "blog_tone", "bissig")
    facts = {"beitraege_gesamt": 12, "links": []}
    pad = "Es waren 12 Beitraege am Tag. " * 20
    assert any("Kommentar" in p for p in B.validate({"title": "t", "body_md": pad}, facts))
    good = "## Die Fakten\n\n" + pad + "\n\n## Kommentar\n\nSchoen, wie " + pad
    assert B.validate({"title": "t", "body_md": good}, facts) == []
    # Schaerfe im Kommentar ersetzt keine Belege: erfundene Zahl und unbelegte Einstufung bleiben Probleme
    bad = good + " Insgesamt 4711 Faelle, alles rechtsextrem."
    probs = " | ".join(B.validate({"title": "t", "body_md": bad}, facts))
    assert "4711" in probs and "rechtsextrem" in probs


def test_prompt_variants():
    bissig, sachlich = B.system_prompt("bissig"), B.system_prompt("sachlich")
    assert "## Kommentar" in bissig and "freie, offene, wehrhafte Demokratie" in bissig
    assert "Privatpersonen" in bissig and "Entmenschlichung" in bissig
    assert "## Kommentar" not in sachlich and "Erfinde nichts" in sachlich and "Erfinde nichts" in bissig


def test_gitlab_403_gives_readable_message_without_token(monkeypatch):
    s = P.get_settings()
    monkeypatch.setattr(s, "blog_gitlab_project", "toddi/blog")
    monkeypatch.setattr(s, "blog_gitlab_token", "glpat-GEHEIM")

    class R:
        status_code = 403
        text = '{"message":"403 Forbidden - insufficient_scope"}'
        def json(self): return {"message": "403 Forbidden - insufficient_scope"}

    monkeypatch.setattr(P.httpx, "request", lambda *a, **k: R())
    with pytest.raises(P.GitLabError) as e:
        P.publish("gitlab", {"title": "t", "excerpt": "e", "body_md": "b", "day": DAY}, "draft")
    msg = str(e.value)
    assert "insufficient_scope" in msg and "Scope `api`" in msg and "GEHEIM" not in msg


def test_partial_failure_keeps_successful_target(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    _local_settings(monkeypatch, repo)
    monkeypatch.setitem(P.PUBLISHERS, "gitlab", lambda post, status: (_ for _ in ()).throw(P.GitLabError("GitLab 403")))
    results, errors = P.publish_all("local,gitlab", POST, "draft")
    assert len(results) == 1 and errors == ["gitlab: GitLab 403"]
    monkeypatch.setitem(P.PUBLISHERS, "local", lambda post, status: (_ for _ in ()).throw(RuntimeError("kaputt")))
    with pytest.raises(P.GitLabError):                       # beide scheitern -> Fehler wird weitergereicht
        P.publish_all("local,gitlab", POST, "draft")


def test_run_records_mirror_error_but_not_rerun(db, monkeypatch, tmp_path):
    _seed(db)
    repo = _fake_repo(tmp_path)
    s = _local_settings(monkeypatch, repo)
    monkeypatch.setattr(s, "blog_publisher", "local,gitlab")
    monkeypatch.setitem(P.PUBLISHERS, "gitlab", lambda post, status: (_ for _ in ()).throw(P.GitLabError("GitLab 403")))
    body = "## Die Fakten\n\nAm Tag erschienen 12 Beitraege. " + "Ein Absatz. " * 40 + "\n\n## Kommentar\n\n" + "Meinung. " * 40
    monkeypatch.setattr(B.get_settings(), "blog_tone", "bissig")
    _fake_llm(monkeypatch, json.dumps({"title": "T", "excerpt": "E", "body_md": body}))
    res = B.run(db, DAY)
    assert res["fehler"] == ["gitlab: GitLab 403"] and res["ziel"]
    assert B.run(db, DAY)["status"] == "uebersprungen"      # nicht nochmal erzeugen (und Modellkosten verursachen)


def test_gitlab_published_via_mr_never_touches_main(monkeypatch):
    s = P.get_settings()
    monkeypatch.setattr(s, "blog_gitlab_project", "toddi/blog")
    monkeypatch.setattr(s, "blog_gitlab_token", "tok")
    monkeypatch.setattr(s, "blog_gitlab_via_mr", True)
    calls = []

    class R:
        status_code = 201
        text = ""
        def __init__(self, url): self.url = url
        def json(self): return {"web_url": "https://gitlab.com/x/-/merge_requests/9"} if "merge_requests" in self.url else {"id": "abc"}

    monkeypatch.setattr(P.httpx, "request", lambda m, url, **kw: calls.append((url, kw)) or R(url))
    link = P.publish("gitlab", {"title": "T", "excerpt": "E", "body_md": "x", "day": DAY}, "published")
    assert link.endswith("/merge_requests/9")
    assert calls[0][1]["json"]["branch"] == "afd-monitor/2026-10-13"       # eigener Branch, nicht main
    assert calls[0][1]["json"]["commit_message"].startswith("Tagesbericht ")
    assert "live" in calls[1][1]["json"]["description"]


def test_post_ends_with_monitor_link(db, monkeypatch):
    _seed(db)
    body = "## Lage\n\nAm Tag erschienen 12 Beitraege. " + "Das ist ein ausfuehrlicher Absatz. " * 25
    _fake_llm(monkeypatch, json.dumps({"title": "T", "excerpt": "K.", "body_md": body}))
    res = B.run(db, DAY, dry_run=True)
    last = res["text"].rstrip().splitlines()[-1]
    assert last == "**Demokratie braucht Transparenz** – [afd-monitor.de](https://afd-monitor.de)"


def test_parse_json_tolerant():
    assert B._parse_json('Hier:\n```json\n{"a": "b"}\n```\nFertig') == {"a": "b"}
    assert B._parse_json('{"a": "unvollstaendig') is None


def test_parse_answer_text_format():
    raw = 'TITEL: Die „Brandmauer" bröckelt\nANRISS: Ein Satz mit "Zitat".\n---TEXT---\n## Die Fakten\n\nZeile 1\n\n## Kommentar\n\nZeile 2\n'
    d = B.parse_answer(raw)
    assert d["title"] == 'Die „Brandmauer" bröckelt' and d["excerpt"] == 'Ein Satz mit "Zitat".'
    assert d["body_md"].startswith("## Die Fakten") and d["body_md"].endswith("Zeile 2")


def test_parse_answer_text_format_in_code_fence():
    d = B.parse_answer("```\nTITEL: T\nANRISS: A\n---TEXT---\nText\n```")
    assert d == {"title": "T", "excerpt": "A", "body_md": "Text"}


def test_parse_json_with_unescaped_quote_is_rescued():
    # So kam die Antwort am 17.10.: vollstaendig, aber mit geradem Anfuehrungszeichen im Text
    raw = '```json\n{\n  "title": "Sachsen-Anhalt im Blockade-Modus",\n  "excerpt": "Die CDU plant einen „Pakt".",\n  "body_md": "Absatz\\n\\nDie „Brandmauer" haelt?"\n}\n```'
    d = B.parse_answer(raw)
    assert d["excerpt"] == 'Die CDU plant einen „Pakt".'
    assert d["body_md"] == 'Absatz\n\nDie „Brandmauer" haelt?'


def test_parse_json_with_raw_newlines():
    assert B._parse_json('{"title": "T", "excerpt": "E", "body_md": "a\nb"}')["body_md"] == "a\nb"


def test_prompt_asks_for_text_format():
    assert "---TEXT---" in B.system_prompt("bissig") and "Antworte NUR mit JSON" not in B.system_prompt("bissig")


# ── Satire ───────────────────────────────────────────────────────────────────

def test_satire_prompt_forbids_invented_quotes():
    sp = B.system_prompt("satire")
    assert "KEINE erfundenen Zitate" in sp and "Satire: " in sp and "Faktenblock" in sp


def test_satire_validation_flags_invented_quote_and_title():
    facts = {"beitraege_gesamt": 12, "links": [], "zusammenfassung": 'Der Kanal schrieb "Wir sind das Volk und so weiter".'}
    body = ('Heute 12 Beitraege. Ein Sprecher sagte angeblich „Wir haben das alles nie so gemeint, ehrlich“. ' * 8)
    probs = " | ".join(B.validate({"title": "Ein ganz normaler Tag", "body_md": body}, facts, "satire"))
    assert 'beginnt nicht mit "Satire:"' in probs and "Zitat steht nicht im Faktenblock" in probs
    ok = ('Heute 12 Beitraege, und wieder hiess es "Wir sind das Volk und so weiter". ' * 8)
    assert B.validate({"title": "Satire: Montag", "body_md": ok}, facts, "satire") == []


def test_satire_run_is_off_by_default_and_draft_only(db, monkeypatch, tmp_path):
    _seed(db)
    s = B.get_settings()
    monkeypatch.setattr(s, "blog_publisher", "file")
    monkeypatch.setattr(s, "blog_output_dir", str(tmp_path))
    monkeypatch.setattr(s, "blog_auto_publish", True)
    assert B.run(db, DAY, satire=True)["status"] == "aus"                 # BLOG_SATIRE=false
    monkeypatch.setattr(s, "blog_satire", True)
    _fake_llm(monkeypatch, "TITEL: Ein Tag im Paralleluniversum\nANRISS: Kurz.\n---TEXT---\n" + ("Heute 12 Beitraege. " * 60))
    res = B.run(db, DAY, satire=True)
    assert res["status"] == "draft"                                       # Satire nie automatisch live
    assert res["titel"].startswith("Satire: ") and res["text"].startswith("*Satire.")
    assert f"/summaries/{DAY.isoformat()}" in res["text"]
    files = list(tmp_path.rglob("*.md"))
    assert len(files) == 1 and files[0].name == f"{DAY.isoformat()}-afd-monitor-satire.md"
    assert "satire" in files[0].read_text() and "afd-monitor" in files[0].read_text()
    assert B.run(db, DAY, satire=True)["status"] == "uebersprungen"      # eigener Merker je Tag

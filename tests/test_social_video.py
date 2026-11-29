"""Video-Post auf Mastodon/Bluesky: Entscheidung, Texte, Bluesky-Ablauf."""
import json
from datetime import date
from types import SimpleNamespace

import httpx

from app.video import social as S

DAY = date(2026, 11, 27)


def test_decide():
    both = ("mastodon", "bluesky")
    assert S.decide({}, True, 8, 21) == "video"
    assert S.decide({}, False, 8, 21) == "wait"
    assert S.decide({}, False, 21, 21) == "text"
    assert S.decide({}, False, 23, -1) == "wait"                       # -1: nie auf Text ausweichen
    assert S.decide({}, True, 8, 21, video_on=False) == "text"
    assert S.decide({"mastodon": {"art": "video"}}, True, 9, 21, platforms=both) == "video"   # Bluesky nachholen
    assert S.decide({"mastodon": {"art": "text"}}, True, 22, 21, platforms=both) == "text"    # nicht mischen
    assert S.decide({"mastodon": {}, "bluesky": {}}, True, 9, 21, platforms=both) == "done"
    assert S.decide({"mastodon": {}}, True, 9, 21, platforms=("mastodon",)) == "done"
    assert S.decide({}, True, 9, 21, platforms=()) == "done"           # nichts eingerichtet


def test_texte():
    t = S.video_text(DAY, "Streit um " + "sehr lange Überschrift " * 30, S.BLUESKY_MAX)
    assert len(t) <= S.BLUESKY_MAX and "27. November 2026" in t and "KI" in t and t.endswith(S.SITE)
    assert "…" in t
    a = S.alt_text(DAY, "Satz eins. " * 300, 1000)
    assert len(a) <= 1000 and a.startswith("Gezeichnete KI-Sprecherfigur")


def test_facets_byte_positionen():
    text = "Ä Presseschau #AfD\nhttps://afd-monitor.de"
    f = S.facets(text)
    raw = text.encode()
    link = next(x for x in f if x["features"][0]["$type"].endswith("#link"))
    tag = next(x for x in f if x["features"][0]["$type"].endswith("#tag"))
    assert raw[link["index"]["byteStart"]:link["index"]["byteEnd"]] == b"https://afd-monitor.de"
    assert raw[tag["index"]["byteStart"]:tag["index"]["byteEnd"]] == b"#AfD" and tag["features"][0]["tag"] == "AfD"


def test_bluesky_ablauf(tmp_path, monkeypatch):
    monkeypatch.setattr(S.time, "sleep", lambda s: None)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00" * 100)
    calls, polls = [], {"n": 0}

    def handler(req: httpx.Request):
        calls.append(f"{req.method} {req.url.host}{req.url.path}")
        p = req.url.path
        if p.endswith("createSession"):
            return httpx.Response(200, json={"accessJwt": "A", "did": "did:plc:x", "didDoc": {"service": [
                {"id": "#atproto_pds", "serviceEndpoint": "https://pds.example.host"}]}})
        if p.endswith("getServiceAuth"):
            assert req.url.params["aud"] == "did:web:pds.example.host"
            return httpx.Response(200, json={"token": "S"})
        if p.endswith("uploadVideo"):
            assert req.headers["authorization"] == "Bearer S"
            return httpx.Response(200, json={"jobId": "j1", "state": "JOB_STATE_CREATED"})
        if p.endswith("getJobStatus"):
            polls["n"] += 1
            js = {"state": "JOB_STATE_RUNNING"} if polls["n"] < 2 else {"state": "JOB_STATE_COMPLETED", "blob": {"ref": "b"}}
            return httpx.Response(200, json={"jobStatus": js})
        if p.endswith("createRecord"):
            rec = json.loads(req.content)["record"]
            assert rec["embed"]["$type"] == "app.bsky.embed.video" and rec["embed"]["video"] == {"ref": "b"}
            assert rec["embed"]["aspectRatio"] == {"width": 1080, "height": 1920} and rec["facets"]
            return httpx.Response(200, json={"uri": "at://did:plc:x/app.bsky.feed.post/3abc"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    settings = SimpleNamespace(bluesky_handle="afd-monitor.de", bluesky_app_password="pw")
    url = S.bluesky_video(settings, video, S.video_text(DAY, "Titel", 300), "alt", client=client)
    assert url == "https://bsky.app/profile/afd-monitor.de/post/3abc"
    assert calls[-1] == "POST pds.example.host/xrpc/com.atproto.repo.createRecord"


def test_bluesky_rueckfall_direkt(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00")

    def handler(req):
        p = req.url.path
        if p.endswith("createSession"):
            return httpx.Response(200, json={"accessJwt": "A", "did": "did:plc:x"})
        if p.endswith("getServiceAuth"):
            return httpx.Response(400, json={"error": "nope"})
        if p.endswith("uploadBlob"):
            assert req.headers["content-type"] == "video/mp4"
            return httpx.Response(200, json={"blob": {"ref": "direct"}})
        if p.endswith("createRecord"):
            assert json.loads(req.content)["record"]["embed"]["video"] == {"ref": "direct"}
            return httpx.Response(200, json={"uri": "at://x/app.bsky.feed.post/9"})
        return httpx.Response(404)

    settings = SimpleNamespace(bluesky_handle="@afd-monitor.de", bluesky_app_password="pw")
    url = S.bluesky_video(settings, video, "t", "a", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert url.endswith("/afd-monitor.de/post/9")


def test_post_videos_merkt_erfolg_und_wiederholt_nur_fehler(monkeypatch, tmp_path):
    saved = []
    monkeypatch.setattr(S, "save_state", lambda db, day, st: saved.append(dict(st)))
    monkeypatch.setattr(S, "mastodon_video", lambda *a: "https://mastodon.social/@afdmonitor/1")

    def boom(*a):
        raise RuntimeError("down")
    monkeypatch.setattr(S, "bluesky_video", boom)
    settings = SimpleNamespace(mastodon_api_base_url="https://m", mastodon_access_token="t",
                               bluesky_handle="h", bluesky_app_password="p")
    draft = SimpleNamespace(title="T", script_text="Text")
    st = S.post_videos(None, settings, DAY, draft, tmp_path / "v.mp4", {})
    assert set(st) == {"mastodon"} and st["mastodon"]["art"] == "video" and len(saved) == 1
    assert S.decide(st, True, 10, 21) == "video"                        # naechster Lauf: nur Bluesky

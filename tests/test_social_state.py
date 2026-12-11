from types import SimpleNamespace

from app import social_state as S


def test_facets_byte_positionen():
    text = "Ä Presseschau #AfD\nhttps://afd-monitor.de"
    f = S.facets(text)
    raw = text.encode()
    link = next(x for x in f if x["features"][0]["$type"].endswith("#link"))
    tag = next(x for x in f if x["features"][0]["$type"].endswith("#tag"))
    assert raw[link["index"]["byteStart"]:link["index"]["byteEnd"]] == b"https://afd-monitor.de"
    assert raw[tag["index"]["byteStart"]:tag["index"]["byteEnd"]] == b"#AfD"


def test_configured():
    s = SimpleNamespace(mastodon_api_base_url="https://m", mastodon_access_token="t",
                        bluesky_handle="", bluesky_app_password="")
    assert S.configured(s) == {"mastodon": True, "bluesky": False}

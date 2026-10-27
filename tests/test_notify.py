import json

import httpx
import pytest

from app import notify


@pytest.fixture()
def env(monkeypatch):
    for k in ("NTFY_URL", "NTFY_TOKEN", "ALERT_TELEGRAM_BOT_TOKEN", "ALERT_TELEGRAM_CHAT_ID",
              "SIGNAL_API_URL", "SIGNAL_SENDER", "SIGNAL_RECIPIENTS", "ALERT_VIRAL"):
        monkeypatch.delenv(k, raising=False)
    sent = []

    def fake_post(url, **kw):
        sent.append((url, kw))
        status = 500 if "kaputt" in url else 201
        return httpx.Response(status, request=httpx.Request("POST", url), text="{}")
    monkeypatch.setattr(notify.httpx, "post", fake_post)
    return monkeypatch, sent


def test_signal_send(env):
    mp, sent = env
    mp.setenv("SIGNAL_API_URL", "http://signal:8080/")
    mp.setenv("SIGNAL_SENDER", "+4915112345678")
    mp.setenv("SIGNAL_RECIPIENTS", "+4917099999999, group.abcdefghijkl==, kaputt-nummer")
    assert notify.configured() == ["Signal"]
    assert notify.send("AfD-Monitor", "Ausfall: Telegram") is True
    url, kw = sent[0]
    assert url == "http://signal:8080/v2/send"
    assert kw["json"] == {"message": "AfD-Monitor\nAusfall: Telegram", "number": "+4915112345678",
                          "recipients": ["+4917099999999", "group.abcdefghijkl=="]}   # ungueltiger Empfaenger verworfen


def test_one_failing_channel_does_not_stop_others(env):
    mp, sent = env
    mp.setenv("NTFY_URL", "https://kaputt.example/thema")
    mp.setenv("SIGNAL_API_URL", "http://signal:8080")
    mp.setenv("SIGNAL_SENDER", "+4915112345678")
    mp.setenv("SIGNAL_RECIPIENTS", "+4917099999999")
    assert notify.send("T", "M") is True
    assert [u for u, _ in sent] == ["https://kaputt.example/thema", "http://signal:8080/v2/send"]


def test_nothing_configured(env):
    _, sent = env
    assert notify.configured() == [] and notify.send("T", "M") is False and sent == []


def test_invalid_sender_is_rejected(env):
    mp, sent = env
    mp.setenv("SIGNAL_API_URL", "http://signal:8080")
    mp.setenv("SIGNAL_SENDER", "015112345678")
    mp.setenv("SIGNAL_RECIPIENTS", "+4917099999999")
    assert notify.send("T", "M") is False and sent == []


def test_health_uses_notify(env):
    mp, sent = env
    from app import health
    mp.setenv("NTFY_URL", "https://ntfy.example/t")
    assert health.send_notification("AfD-Monitor", "x") is True and sent[0][0] == "https://ntfy.example/t"


def test_viral_summary_only_when_enabled(env):
    from types import SimpleNamespace
    from app.pipeline import reactions as R
    mp, sent = env
    mp.setenv("NTFY_URL", "https://ntfy.example/t")
    hits = [(SimpleNamespace(channel_or_account=f"k{i}", url=f"https://x/{i}"), "300 Replies") for i in range(7)]
    R._notify_viral(hits)
    assert sent == []                                            # ALERT_VIRAL nicht gesetzt
    mp.setenv("ALERT_VIRAL", "true")
    R._notify_viral(hits)
    body = sent[0][1]["content"].decode()
    assert "7 Beitrag/Beiträge" in body and "k4" in body and "k5" not in body and "2 weitere" in body


def test_uuid_recipient_allowed():
    assert notify.signal_recipients("0f3c2a1e-5b6d-4e7f-8a9b-0c1d2e3f4a5b, +4917099999999, nix") == \
        ["0f3c2a1e-5b6d-4e7f-8a9b-0c1d2e3f4a5b", "+4917099999999"]

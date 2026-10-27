import httpx
import pytest

from app import signal_setup as S


@pytest.fixture()
def calls(monkeypatch):
    seen = []

    def handler(request):
        seen.append((request.method, request.url.raw_path.decode().split("?")[0] if "/join" in request.url.path else request.url.path,
                     request.content.decode() or None))
        if request.url.path.startswith("/v1/groups/"):
            return httpx.Response(200, json=[{"id": "group.abcdEFGH1234==", "name": "AfD-Monitor Alarme"}])
        if "captcha-noetig" in request.url.path:
            return httpx.Response(400, json={"error": "Captcha required for verification"})
        return httpx.Response(201 if request.method == "POST" else 204)
    real = httpx.Client
    monkeypatch.setattr(S.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setenv("SIGNAL_API_URL", "http://signal:8080")
    return seen


def test_register_verify_profile(calls, capsys):
    assert S.main(["register", "+49 151 12345678", "--captcha", " signalcaptcha://abc "]) == 0
    assert calls[-1] == ("POST", "/v1/register/+4915112345678", '{"use_voice":false,"captcha":"signalcaptcha://abc"}')
    assert S.main(["verify", "+4915112345678", "123-456"]) == 0
    assert calls[-1][:2] == ("POST", "/v1/register/+4915112345678/verify/123456")
    assert S.main(["profile", "+4915112345678", "AfD-Monitor Alarme"]) == 0
    assert calls[-1] == ("PUT", "/v1/profiles/+4915112345678", '{"name":"AfD-Monitor Alarme"}')


def test_groups_lists_ids(calls, capsys):
    assert S.main(["groups", "+4915112345678"]) == 0
    assert "group.abcdEFGH1234==   AfD-Monitor Alarme" in capsys.readouterr().out


def test_bad_number_and_captcha_hint(calls, capsys):
    with pytest.raises(SystemExit):
        S.main(["register", "015112345678"])
    assert calls == []


def test_join_group(calls):
    assert S.main(["join", "+4915112345678", "group.abc/DEF+=="]) == 0
    assert calls[-1][:2] == ("POST", "/v1/groups/+4915112345678/group.abc%2FDEF%2B%3D%3D/join")

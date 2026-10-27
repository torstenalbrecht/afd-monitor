import os
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

TEAM = "demo.cloudflareaccess.com"
AUD = "aud-tag-123"
os.environ.update(DATABASE_URL="sqlite://", REDIS_URL="redis://localhost:6379/0", ADMIN_SECRET="geheim",
                  CF_ACCESS_TEAM_DOMAIN=TEAM, CF_ACCESS_AUD=AUD)

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(key=KEY, aud=AUD, iss=f"https://{TEAM}", exp=3600):
    return jwt.encode({"aud": aud, "iss": iss, "exp": int(time.time()) + exp, "email": "t@example.org"},
                      key, algorithm="RS256")


def getter(tok):   # Ersatz fuer den JWKS-Abruf: liefert den oeffentlichen Schluessel von KEY
    return KEY.public_key()


def test_verify_accepts_valid():
    from app import cf_access
    assert cf_access.verify(token(), getter)["email"] == "t@example.org"


@pytest.mark.parametrize("tok", [
    "irgendwas", "", token(key=OTHER), token(aud="falsch"), token(iss="https://evil.example"), token(exp=-10)])
def test_verify_rejects(tok):
    from app import cf_access
    assert cf_access.verify(tok, getter) is None


def test_disabled_without_config(monkeypatch):
    from app import cf_access
    monkeypatch.delenv("CF_ACCESS_AUD")
    assert cf_access.verify(token(), getter) is None


@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient
    from app import cf_access, main
    monkeypatch.setattr(cf_access, "_signing_key", lambda t: KEY.public_key())
    return TestClient(main.app, raise_server_exceptions=False)


def test_forged_header_no_longer_bypasses(client):
    r = client.get("/admin/channels", headers={"Cf-Access-Jwt-Assertion": "gefaelscht"})
    assert r.status_code == 401                     # frueher: durchgelassen


def test_no_credentials_blocked(client):
    assert client.get("/admin/channels").status_code == 401


def test_valid_token_passes_middleware(client):
    r = client.get("/admin/channels", headers={"Cf-Access-Jwt-Assertion": token()})
    assert r.status_code != 401                     # (500 wegen leerer Test-DB ist hier egal)


def test_wrong_signature_blocked(client):
    r = client.get("/admin/channels", headers={"Cf-Access-Jwt-Assertion": token(key=OTHER)})
    assert r.status_code == 401


def test_secret_cookie_still_works(client):
    r = client.get("/admin/channels", cookies={"admin_session": main_session()})
    assert r.status_code != 401


def test_onion_host_blocked(client):
    r = client.get("/admin/channels", headers={"host": "abcdef.onion", "Cf-Access-Jwt-Assertion": token()},
                   cookies={"admin_session": main_session()})
    assert r.status_code == 404


def test_public_pages_unaffected(client):
    assert client.get("/robots.txt", headers={"host": "abcdef.onion"}).status_code == 200


def main_session():
    from app import main
    return main._session_token("geheim")


def test_cookie_never_contains_password(client):
    r = client.post("/admin/login", data={"secret": "geheim"}, follow_redirects=False)
    assert r.status_code == 303
    assert "geheim" not in r.headers.get("set-cookie", "")
    assert client.get("/admin/channels", cookies={"admin_session": "geheim"}).status_code == 401   # altes Klartext-Cookie


def test_login_bruteforce_limited(client):
    from app import main
    main._login_fails.clear()
    for _ in range(main.LOGIN_MAX_FAILS):
        assert client.post("/admin/login", data={"secret": "falsch"}).status_code == 401
    assert client.post("/admin/login", data={"secret": "geheim"}).status_code == 429
    main._login_fails.clear()


def test_admin_closed_without_any_auth(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setattr(main, "ADMIN_SECRET", "")
    monkeypatch.setattr(main, "ADMIN_ALLOW_OPEN", False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    assert TestClient(main.app).get("/admin/channels").status_code == 503

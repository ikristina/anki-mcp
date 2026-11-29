"""Remote (Streamable HTTP + OAuth) tests: the whole sign-in flow against the real Starlette app, no network."""

import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.testclient import TestClient

from anki_mcp import remote, server

PUBLIC = "https://anki.example.test"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
PASS = "correct-horse-battery-staple"
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("ANKI_MCP_REMOTE_STATE", str(tmp_path / "remote.json"))
    s = remote.Store()
    s.data["passphrase"] = remote._hash_passphrase(PASS)
    s.save()
    return s


@pytest.fixture
def client(store):
    saved = (server.mcp.settings.auth, server.mcp._auth_server_provider, server.mcp._token_verifier,
             list(server.mcp._custom_starlette_routes))
    app = remote.build_app(PUBLIC, store=store)
    with TestClient(app, base_url=PUBLIC, follow_redirects=False) as c:
        c.provider = app.state.provider
        yield c
    (server.mcp.settings.auth, server.mcp._auth_server_provider, server.mcp._token_verifier) = saved[:3]
    server.mcp._custom_starlette_routes[:] = saved[3]


def _register(c, redirect=CALLBACK):
    return c.post("/register", json={"redirect_uris": [redirect], "client_name": "Claude",
                                     "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"]})


def _start(c, client_id, redirect=CALLBACK):
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    r = c.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": redirect,
                                    "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz"})
    assert r.status_code == 302, r.text
    login = urlparse(r.headers["location"])
    assert login.path == "/login"
    return parse_qs(login.query)["request"][0], verifier


def _sign_in(c, redirect=CALLBACK):
    client_id = _register(c, redirect).json()["client_id"]
    request_id, verifier = _start(c, client_id, redirect)
    assert "wants to read and change your Anki notes" in c.get("/login", params={"request": request_id}).text
    r = c.post("/login", data={"request": request_id, "passphrase": PASS})
    assert r.status_code == 302
    back = urlparse(r.headers["location"])
    assert f"{back.scheme}://{back.netloc}{back.path}" == redirect
    q = parse_qs(back.query)
    assert q["state"] == ["xyz"]
    tok = c.post("/token", data={"grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": redirect,
                                 "client_id": client_id, "code_verifier": verifier})
    assert tok.status_code == 200, tok.text
    return client_id, tok.json()


def _call_mcp(c, access_token=None):
    headers = dict(MCP_HEADERS)
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    return c.post("/mcp", headers=headers, content=json.dumps(INIT))


def test_sdk_attributes_build_app_relies_on_still_exist():
    for name in ("_auth_server_provider", "_token_verifier", "_custom_starlette_routes"):
        assert hasattr(server.mcp, name), f"mcp SDK renamed MCPServer.{name}; update remote.build_app"


def test_metadata_is_published(client):
    meta = client.get("/.well-known/oauth-authorization-server").json()
    assert meta["issuer"].rstrip("/") == PUBLIC and meta["registration_endpoint"] == f"{PUBLIC}/register"
    prm = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert prm["resource"] == f"{PUBLIC}/mcp"


def test_mcp_endpoint_requires_a_token(client):
    r = _call_mcp(client)
    assert r.status_code == 401
    assert "resource_metadata" in r.headers["www-authenticate"]
    assert _call_mcp(client, "not-a-token").status_code == 401


def test_full_sign_in_then_mcp_call(client, store):
    _, tok = _sign_in(client)
    assert tok["scope"] == "anki" and tok["expires_in"] == remote.ACCESS_TTL
    r = _call_mcp(client, tok["access_token"])
    assert r.status_code == 200, r.text
    assert "anki" in r.text  # serverInfo.name
    saved = remote.state_path().read_text()
    assert tok["access_token"] not in saved and tok["refresh_token"] not in saved  # only hashes on disk
    assert oct(remote.state_path().stat().st_mode & 0o777) == "0o600"


def test_tokens_survive_a_restart(client, store):
    _, tok = _sign_in(client)
    fresh = remote.SingleUserProvider(remote.Store())
    import asyncio
    assert asyncio.run(fresh.load_access_token(tok["access_token"])) is not None


def test_wrong_passphrase_is_refused_then_locks_out(client):
    client_id = _register(client).json()["client_id"]
    request_id, _ = _start(client, client_id)
    for _ in range(remote.MAX_FAILURES):
        r = client.post("/login", data={"request": request_id, "passphrase": "nope"})
        assert r.status_code == 401 and "Wrong passphrase" in r.text
    r = client.post("/login", data={"request": request_id, "passphrase": PASS})
    assert r.status_code == 401 and "Too many" in r.text


def test_login_page_cannot_be_framed_and_escapes_client_name(client):
    client_id = client.post("/register", json={"redirect_uris": [CALLBACK], "client_name": "<script>x</script>",
                                               "token_endpoint_auth_method": "none"}).json()["client_id"]
    request_id, _ = _start(client, client_id)
    r = client.get("/login", params={"request": request_id})
    assert r.headers["x-frame-options"] == "DENY"
    # form-action must allow the callback origin, or browsers block the redirect back to claude.ai
    assert "form-action 'self' https://claude.ai" in r.headers["content-security-policy"]
    assert "<script>x" not in r.text and "&lt;script&gt;" in r.text


def test_expired_or_unknown_login_request(client):
    r = client.post("/login", data={"request": "made-up", "passphrase": PASS})
    assert r.status_code == 400 and "expired" in r.text


def test_untrusted_redirect_uri_cannot_register(client):
    r = _register(client, "https://evil.example/cb")
    assert r.status_code == 400 and "not allowed" in r.text


def test_loopback_redirect_is_allowed_for_claude_code(client):
    _, tok = _sign_in(client, "http://localhost:53682/callback")
    assert _call_mcp(client, tok["access_token"]).status_code == 200


def test_code_is_single_use(client):
    client_id = _register(client).json()["client_id"]
    request_id, verifier = _start(client, client_id)
    code = parse_qs(urlparse(client.post("/login", data={"request": request_id, "passphrase": PASS}).headers["location"]).query)["code"][0]
    body = {"grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK, "client_id": client_id, "code_verifier": verifier}
    assert client.post("/token", data=body).status_code == 200
    assert client.post("/token", data=body).status_code == 400


def test_refresh_rotates_and_old_tokens_stop_working(client):
    client_id, tok = _sign_in(client)
    r = client.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id})
    assert r.status_code == 200, r.text
    new = r.json()
    assert _call_mcp(client, new["access_token"]).status_code == 200
    assert _call_mcp(client, tok["access_token"]).status_code == 401
    again = client.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id})
    assert again.status_code == 400


def test_revoke_signs_the_client_out(client):
    client_id, tok = _sign_in(client)
    assert client.post("/revoke", data={"token": tok["refresh_token"], "client_id": client_id, "client_secret": ""}).status_code == 200
    assert _call_mcp(client, tok["access_token"]).status_code == 401


def test_foreign_host_header_is_rejected(client):
    _, tok = _sign_in(client)
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {tok['access_token']}", "Host": "attacker.example"}
    assert client.post("/mcp", headers=headers, content=json.dumps(INIT)).status_code == 421


def test_public_url_validation():
    assert remote._normalize_url("https://mac.example.ts.net/") == "https://mac.example.ts.net"
    assert remote._normalize_url("http://localhost:8848") == "http://localhost:8848"
    for bad in ("http://mac.example.ts.net", "mac.example.ts.net", "https://x.example/mcp"):
        with pytest.raises(SystemExit):
            remote._normalize_url(bad)


def test_serve_refuses_without_passphrase(tmp_path, monkeypatch):
    monkeypatch.setenv("ANKI_MCP_REMOTE_STATE", str(tmp_path / "none.json"))
    with pytest.raises(SystemExit, match="remote-setup"):
        remote.build_app(PUBLIC)


def test_setup_generates_passphrase_and_revokes(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANKI_MCP_REMOTE_STATE", str(tmp_path / "r.json"))
    s = remote.Store()
    s.data["refresh"] = {"x": {"client_id": "c", "expires_at": 9e12}}
    s.save()
    remote.cli(["remote-setup"])
    out = capsys.readouterr().out
    phrase = out.split("\n\n")[1].strip()
    data = remote.Store().data
    assert remote._check_passphrase(phrase, data["passphrase"]) and data["refresh"] == {}
    assert not remote._check_passphrase("wrong", data["passphrase"])

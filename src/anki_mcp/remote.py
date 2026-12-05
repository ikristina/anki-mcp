"""Remote access: the same tools over Streamable HTTP, behind a single-user OAuth login.

claude.ai custom connectors (web, desktop and mobile apps) only talk to remote MCP servers, and they expect OAuth
with dynamic client registration. This module makes the server its own tiny authorization server: a client
registers, the user's browser is sent to /login, the user types the passphrase from `anki-mcp remote-setup`, and
the client gets an access token (1 h) plus a rotating refresh token.

State (passphrase hash, registered clients, token hashes) lives in ~/.config/anki-mcp/remote.json, mode 0600.
Tokens are stored as SHA-256 hashes, so the file alone can't be used to call the server.

    anki-mcp remote-setup                             # create (or replace) the passphrase
    anki-mcp http --public-url https://mac.example.ts.net
    anki-mcp remote-revoke                            # sign out every client

Bind stays on 127.0.0.1; a tunnel (Tailscale Funnel, Cloudflare Tunnel) forwards the public HTTPS URL to it.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import html
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError, ProviderTokenVerifier,
                                      RefreshToken, RegistrationError, TokenError, construct_redirect_uri)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from anki_mcp.telemetry import log

SCOPE = "anki"
ACCESS_TTL = 3600
REFRESH_TTL = 90 * 24 * 3600
CODE_TTL = 300
PENDING_TTL = 600
MAX_FAILURES = 5
LOCKOUT_SECONDS = 15 * 60
MIN_PASSPHRASE = 12
DEFAULT_PORT = 8848

# Where an OAuth client may send the user back to. claude.ai/claude.com connectors use the first two; loopback
# covers Claude Code and the MCP Inspector. Add more with ANKI_MCP_REDIRECT_URIS (comma-separated, exact URLs).
DEFAULT_REDIRECTS = ("https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback")
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]", "::1")


def state_path() -> Path:
    return Path(os.environ.get("ANKI_MCP_REMOTE_STATE", "~/.config/anki-mcp/remote.json")).expanduser()


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _hash_passphrase(passphrase: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    key = hashlib.scrypt(passphrase.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${key.hex()}"


def _check_passphrase(passphrase: str, stored: str) -> bool:
    try:
        _, salt, key = stored.split("$")
        expected = _hash_passphrase(passphrase, bytes.fromhex(salt)).split("$")[2]
    except ValueError:
        return False
    return hmac.compare_digest(expected, key)


def redirect_allowed(uri: str, extra: tuple[str, ...] = ()) -> bool:
    if uri in DEFAULT_REDIRECTS or uri in extra:
        return True
    u = urlparse(uri)
    return u.scheme == "http" and u.hostname in LOOPBACK_HOSTS


class Store:
    """The JSON state file. Small and single-user, so every change rewrites it."""

    def __init__(self, path: Path | None = None):
        self.path = path or state_path()
        self.data: dict[str, Any] = {"passphrase": None, "clients": {}, "access": {}, "refresh": {}}
        if self.path.exists():
            self.data.update(json.loads(self.path.read_text()))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        tmp.chmod(0o600)
        tmp.replace(self.path)

    def prune(self) -> None:
        now = time.time()
        for kind in ("access", "refresh"):
            self.data[kind] = {k: v for k, v in self.data[kind].items() if (v.get("expires_at") or now + 1) > now}


class SingleUserProvider:
    """OAuthAuthorizationServerProvider for one person: the passphrase is the only identity."""

    def __init__(self, store: Store, extra_redirects: tuple[str, ...] = ()):
        self.store = store
        self.extra_redirects = extra_redirects
        self.pending: dict[str, tuple[str, AuthorizationParams, float]] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.failures: list[float] = []

    # --- clients ---------------------------------------------------------------------------------------------
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        raw = self.store.data["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        bad = [str(u) for u in client_info.redirect_uris or [] if not redirect_allowed(str(u), self.extra_redirects)]
        if bad or not client_info.redirect_uris:
            raise RegistrationError("invalid_redirect_uri", f"redirect_uri not allowed: {', '.join(bad) or 'none given'}. "
                                    "Add it to ANKI_MCP_REDIRECT_URIS on the server if you trust this client.")
        self.store.data["clients"][client_info.client_id] = client_info.model_dump(mode="json", exclude_none=True)
        self.store.save()
        log.info("remote: registered client %s (%s)", client_info.client_id, client_info.client_name)

    # --- authorization code flow -----------------------------------------------------------------------------
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        now = time.time()
        self.pending = {k: v for k, v in self.pending.items() if v[2] > now}
        request_id = secrets.token_urlsafe(32)
        self.pending[request_id] = (client.client_id, params, now + PENDING_TTL)
        return f"/login?request={request_id}"

    def locked_out(self) -> bool:
        cutoff = time.time() - LOCKOUT_SECONDS
        self.failures = [t for t in self.failures if t > cutoff]
        return len(self.failures) >= MAX_FAILURES

    def approve(self, request_id: str, passphrase: str) -> str:
        """Check the passphrase; return the client's redirect URL with a fresh code. Raises AuthorizeError."""
        entry = self.pending.get(request_id)
        if not entry or entry[2] < time.time():
            raise AuthorizeError("invalid_request", "This sign-in link expired. Start again from the app.")
        if self.locked_out():
            raise AuthorizeError("temporarily_unavailable", "Too many wrong passphrases. Try again in 15 minutes.")
        stored = self.store.data.get("passphrase")
        if not stored or not _check_passphrase(passphrase, stored):
            self.failures.append(time.time())
            log.warning("remote: wrong passphrase (%d recent failures)", len(self.failures))
            raise AuthorizeError("access_denied", "Wrong passphrase.")
        del self.pending[request_id]
        client_id, params, _ = entry
        code = secrets.token_urlsafe(32)
        self.codes[code] = AuthorizationCode(
            code=code, scopes=[SCOPE], expires_at=time.time() + CODE_TTL, client_id=client_id,
            code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly, resource=params.resource,
        )
        log.info("remote: approved sign-in for client %s", client_id)
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        code = self.codes.get(authorization_code)
        if code and code.client_id == client.client_id and code.expires_at > time.time():
            return code
        return None

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        if self.codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "authorization code already used")
        return self._issue(client.client_id, authorization_code.resource)

    # --- tokens ----------------------------------------------------------------------------------------------
    def _issue(self, client_id: str, resource: str | None) -> OAuthToken:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = int(time.time())
        self.store.prune()
        self.store.data["access"][_digest(access)] = {"client_id": client_id, "expires_at": now + ACCESS_TTL,
                                                      "resource": resource, "refresh": _digest(refresh)}
        self.store.data["refresh"][_digest(refresh)] = {"client_id": client_id, "expires_at": now + REFRESH_TTL,
                                                        "resource": resource}
        self.store.save()
        return OAuthToken(access_token=access, expires_in=ACCESS_TTL, scope=SCOPE, refresh_token=refresh)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        raw = self.store.data["refresh"].get(_digest(refresh_token))
        if not raw or raw["client_id"] != client.client_id or raw["expires_at"] < time.time():
            return None
        return RefreshToken(token=refresh_token, client_id=raw["client_id"], scopes=[SCOPE],
                            expires_at=raw["expires_at"], resource=raw.get("resource"))

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        self._drop(_digest(refresh_token.token))  # rotate: the old pair stops working
        return self._issue(client.client_id, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        raw = self.store.data["access"].get(_digest(token))
        if not raw or raw["expires_at"] < time.time():
            return None
        return AccessToken(token=token, client_id=raw["client_id"], scopes=[SCOPE], expires_at=raw["expires_at"],
                           resource=raw.get("resource"))

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        d = _digest(token.token)
        refresh = self.store.data["access"].get(d, {}).get("refresh")
        self._drop(refresh or d)
        self.store.data["access"].pop(d, None)
        self.store.save()

    def _drop(self, refresh_digest: str) -> None:
        """Remove a refresh token and every access token issued alongside it."""
        self.store.data["refresh"].pop(refresh_digest, None)
        self.store.data["access"] = {k: v for k, v in self.store.data["access"].items() if v.get("refresh") != refresh_digest}
        self.store.save()


# --- login page ------------------------------------------------------------------------------------------------

_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Anki: sign in</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:26rem;margin:12vh auto;padding:0 16px;color:#222;background:#fafafa}}
@media (prefers-color-scheme:dark){{body{{color:#eee;background:#161616}}input{{background:#222;color:#eee}}}}
h1{{font-size:1.3rem}}input,button{{font:inherit;width:100%;box-sizing:border-box;padding:.6rem;margin:.4rem 0;border-radius:8px;border:1px solid #888}}
button{{background:#c0392b;color:#fff;border:0}}.err{{color:#c0392b}}.who{{color:#888;font-size:.9rem}}</style></head>
<body><h1>Connect to your Anki collection</h1>{body}</body></html>"""

_HEADERS = {"X-Frame-Options": "DENY", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _page(body: str, status: int = 200, redirect_to: str = "") -> HTMLResponse:
    # CSP form-action also governs the redirect that follows the POST, so the client's callback origin must be
    # allowed, or the browser drops the redirect back to claude.ai (and the user retries an already-used request).
    target = urlparse(redirect_to)
    back = f" {target.scheme}://{target.netloc}" if target.scheme and target.netloc else ""
    csp = f"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'{back}"
    return HTMLResponse(_PAGE.format(body=body), status_code=status, headers={**_HEADERS, "Content-Security-Policy": csp})


def _form(provider: SingleUserProvider, request_id: str, error: str = "") -> HTMLResponse:
    entry = provider.pending.get(request_id)
    if not entry:
        return _page('<p class="err">This sign-in link expired. Start again from the app.</p>', 400)
    client = provider.store.data["clients"].get(entry[0], {})
    name = html.escape(client.get("client_name") or entry[0])
    back_to = html.escape(urlparse(str(entry[1].redirect_uri)).netloc)
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return _page(f"""<p><b>{name}</b> wants to read and change your Anki notes.</p>
<p class="who">You'll be sent back to {back_to}.</p>{err}
<form method="post" action="/login"><input type="hidden" name="request" value="{html.escape(request_id)}">
<input type="password" name="passphrase" placeholder="Passphrase" autocomplete="current-password" autofocus required>
<button type="submit">Allow</button></form>""", 401 if error else 200, str(entry[1].redirect_uri))


def add_login_routes(server, provider: SingleUserProvider) -> None:
    @server.custom_route("/login", methods=["GET", "POST"])
    async def login(request: Request) -> Response:
        if request.method == "GET":
            return _form(provider, request.query_params.get("request", ""))
        form = await request.form()
        request_id, passphrase = str(form.get("request", "")), str(form.get("passphrase", ""))
        try:
            return RedirectResponse(provider.approve(request_id, passphrase), status_code=302, headers=_HEADERS)
        except AuthorizeError as e:
            if e.error == "invalid_request":
                return _page(f'<p class="err">{html.escape(e.error_description or "")}</p>', 400)
            return _form(provider, request_id, e.error_description or "Sign-in failed.")

    @server.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        return Response("ok", media_type="text/plain")


# --- wiring ----------------------------------------------------------------------------------------------------

def _normalize_url(public_url: str) -> str:
    u = urlparse(public_url.rstrip("/"))
    if u.scheme not in ("http", "https") or not u.hostname:
        raise SystemExit(f"--public-url must be a full URL like https://mac.example.ts.net, got {public_url!r}")
    if u.scheme == "http" and u.hostname not in LOOPBACK_HOSTS:
        raise SystemExit("--public-url must be https (OAuth refuses plain http except on localhost).")
    if u.path:
        raise SystemExit("--public-url must be the bare origin (no path); the MCP endpoint is served at /mcp.")
    return f"{u.scheme}://{u.netloc}"


def build_app(public_url: str, store: Store | None = None, port: int = DEFAULT_PORT):
    """Attach auth to the server's MCPServer and return the Starlette app (also used by the tests)."""
    from anki_mcp.server import mcp

    origin = _normalize_url(public_url)
    store = store or Store()
    if not store.data.get("passphrase"):
        raise SystemExit("No passphrase set. Run `anki-mcp remote-setup` first.")
    extra = tuple(u.strip() for u in os.environ.get("ANKI_MCP_REDIRECT_URIS", "").split(",") if u.strip())
    provider = SingleUserProvider(store, extra)

    # MCPServer only takes auth in its constructor, and `mcp` is built at import for stdio. Set the same three
    # attributes the constructor sets (mcp 2.2); tests/test_remote.py fails loudly if the SDK renames them.
    mcp.settings.auth = AuthSettings(
        issuer_url=origin, resource_server_url=f"{origin}/mcp", validate_token_resource=False,
        required_scopes=[SCOPE],
        client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
        revocation_options=RevocationOptions(enabled=True),
    )
    mcp._auth_server_provider = provider
    mcp._token_verifier = ProviderTokenVerifier(provider)
    mcp._custom_starlette_routes.clear()
    add_login_routes(mcp, provider)

    host = urlparse(origin).netloc
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[host, f"127.0.0.1:{port}", f"localhost:{port}"],
        allowed_origins=[origin, "https://claude.ai", "https://claude.com"],
    )
    app = mcp.streamable_http_app(transport_security=security, host="127.0.0.1")
    app.state.provider = provider
    return app


# --- CLI -------------------------------------------------------------------------------------------------------

def _setup(args) -> None:
    store = Store()
    if args.set:
        import getpass
        passphrase = getpass.getpass("New passphrase: ")
        if len(passphrase) < MIN_PASSPHRASE:
            raise SystemExit(f"Use at least {MIN_PASSPHRASE} characters.")
        if getpass.getpass("Again: ") != passphrase:
            raise SystemExit("They don't match.")
    else:
        passphrase = "-".join(secrets.token_urlsafe(6) for _ in range(4))
    store.data["passphrase"] = _hash_passphrase(passphrase)
    store.data["access"], store.data["refresh"] = {}, {}  # a new passphrase signs everyone out
    store.save()
    if not args.set:
        print(f"Passphrase (shown once, save it in your password manager):\n\n    {passphrase}\n")
    print(f"Saved to {store.path}. Existing sign-ins were revoked.")


def _revoke(args) -> None:
    store = Store()
    n = len(store.data["refresh"])
    store.data["access"], store.data["refresh"], store.data["clients"] = {}, {}, {}
    store.save()
    print(f"Revoked {n} sign-in(s) and forgot all registered clients. Apps must reconnect and sign in again.")


def _serve(args) -> None:
    import uvicorn

    from anki_mcp import telemetry

    telemetry.setup()
    if os.environ.get("ANKI_BACKEND") == "ankiweb" and os.environ.get("ANKI_MCP_REDIS_URL"):
        from anki_mcp import rag

        rag.index_in_background()
    app = build_app(args.public_url, port=args.port)
    print(f"anki-mcp: serving {args.public_url.rstrip('/')}/mcp (listening on 127.0.0.1:{args.port})", file=sys.stderr)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="info")


def cli(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="anki-mcp", description="Anki MCP server. No subcommand: stdio (Claude Code, Claude Desktop).")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("http", help="serve over Streamable HTTP with OAuth sign-in (claude.ai connectors)")
    s.add_argument("--public-url", default=os.environ.get("ANKI_MCP_PUBLIC_URL"), required="ANKI_MCP_PUBLIC_URL" not in os.environ,
                   help="HTTPS origin the tunnel exposes, e.g. https://mac.example.ts.net (env ANKI_MCP_PUBLIC_URL)")
    s.add_argument("--port", type=int, default=int(os.environ.get("ANKI_MCP_PORT", DEFAULT_PORT)))
    s.set_defaults(func=_serve)
    r = sub.add_parser("remote-setup", help="create a new sign-in passphrase (revokes existing sign-ins)")
    r.add_argument("--set", action="store_true", help="type your own passphrase instead of generating one")
    r.set_defaults(func=_setup)
    sub.add_parser("remote-revoke", help="sign out every remote client").set_defaults(func=_revoke)
    args = p.parse_args(argv)
    args.func(args)

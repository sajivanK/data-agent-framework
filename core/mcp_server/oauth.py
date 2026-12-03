"""Built-in OAuth for the HTTP server (M5.3 part 2): one owner, one password.

Remote MCP clients (Claude custom connectors, ChatGPT developer mode) connect over
HTTPS and accept only OAuth or no authentication. This is the smallest OAuth 2.1
authorization server that is still correct, built on the MCP SDK's handlers
(metadata, dynamic client registration, PKCE, token endpoint, revocation):

1. The client registers itself (dynamic client registration) and starts the flow.
2. /authorize sends the browser to /login, which shows which client asks and where
   it will send you back. You approve with the owner password (MCP_OWNER_PASSWORD).
3. The client gets a short-lived authorization code, exchanges it with its PKCE
   verifier for an access token (1 hour) and a refresh token (30 days, rotated).

Every token gives the same read-only access the stdio server has: the seven tools,
running as analytics_reader. Tokens live in memory, so a restart signs clients out;
they reconnect with the password. Five wrong passwords lock the login for 15 minutes.
"""

from __future__ import annotations

import hmac
import html
import logging
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError,
                                      RefreshToken, TokenError, construct_redirect_uri)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

log = logging.getLogger("daf.mcp.oauth")

SCOPE = "fm.read"
CODE_TTL = 300
ACCESS_TTL = 3600
REFRESH_TTL = 30 * 24 * 3600
PENDING_TTL = 600
MAX_FAILURES = 5
LOCKOUT = 15 * 60
MIN_PASSWORD = 12


@dataclass
class _Pending:
    client: OAuthClientInformationFull
    params: AuthorizationParams
    created: float = field(default_factory=time.time)


class OwnerPasswordProvider:
    """OAuthAuthorizationServerProvider for a single owner password."""

    def __init__(self, password: str, public_url: str):
        if len(password) < MIN_PASSWORD:
            raise ValueError(f"MCP_OWNER_PASSWORD must have at least {MIN_PASSWORD} characters")
        self._password = password.encode()
        self.public_url = public_url.rstrip("/")
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self.pending: dict[str, _Pending] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.access: dict[str, AccessToken] = {}
        self.refresh: dict[str, RefreshToken] = {}
        self._failures: list[float] = []

    # Clients (dynamic registration) -------------------------------------------------
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        self.clients[client_info.client_id] = client_info
        log.info("client registered: %s (%s)", client_info.client_name or "unnamed", client_info.client_id)

    # Authorization: send the browser to the owner's login page ----------------------
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        self._expire()
        request_id = secrets.token_urlsafe(32)
        self.pending[request_id] = _Pending(client, params)
        return f"{self.public_url}/login?request={request_id}"

    def locked(self) -> bool:
        now = time.time()
        self._failures = [t for t in self._failures if now - t < LOCKOUT]
        return len(self._failures) >= MAX_FAILURES

    def approve(self, request_id: str, password: str) -> str | None:
        """The redirect back to the client with a code, or None for a wrong password."""
        pending = self.pending.get(request_id)
        if pending is None:
            raise AuthorizeError("invalid_request", "This login link has expired. Start again from the client.")
        if not hmac.compare_digest(password.encode(), self._password):
            self._failures.append(time.time())
            log.warning("wrong owner password for client %s", pending.client.client_id)
            return None
        del self.pending[request_id]
        code = secrets.token_urlsafe(32)
        p = pending.params
        self.codes[code] = AuthorizationCode(
            code=code, scopes=p.scopes or [SCOPE], expires_at=time.time() + CODE_TTL,
            client_id=pending.client.client_id, code_challenge=p.code_challenge, redirect_uri=p.redirect_uri,
            redirect_uri_provided_explicitly=p.redirect_uri_provided_explicitly, resource=p.resource,
            subject="owner")
        log.info("owner approved client %s", pending.client.client_name or pending.client.client_id)
        return construct_redirect_uri(str(p.redirect_uri), code=code, state=p.state)

    # Tokens -------------------------------------------------------------------------
    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        code = self.codes.get(authorization_code)
        if code and code.client_id == client.client_id and code.expires_at > time.time():
            return code
        return None

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        if self.codes.pop(authorization_code.code, None) is None:  # single use
            raise TokenError("invalid_grant", "authorization code already used")
        return self._issue(client.client_id, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        token = self.refresh.get(refresh_token)
        if token and token.client_id == client.client_id and (token.expires_at or 0) > time.time():
            return token
        return None

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        self.refresh.pop(refresh_token.token, None)  # rotate
        return self._issue(client.client_id, scopes or refresh_token.scopes, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        access = self.access.get(token)
        if access and (access.expires_at or 0) > time.time():
            return access
        self.access.pop(token, None)
        return None

    async def revoke_token(self, token) -> None:
        self.access.pop(token.token, None)
        self.refresh.pop(token.token, None)

    def _issue(self, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        now = int(time.time())
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.access[access] = AccessToken(token=access, client_id=client_id, scopes=scopes,
                                          expires_at=now + ACCESS_TTL, resource=resource, subject="owner")
        self.refresh[refresh] = RefreshToken(token=refresh, client_id=client_id, scopes=scopes,
                                             expires_at=now + REFRESH_TTL, resource=resource, subject="owner")
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
                          refresh_token=refresh, scope=" ".join(scopes))

    def _expire(self) -> None:
        now = time.time()
        for rid in [r for r, p in self.pending.items() if now - p.created > PENDING_TTL]:
            del self.pending[rid]
        for c in [c for c, v in self.codes.items() if v.expires_at < now]:
            del self.codes[c]


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Approve access</title>
<style>body{{font-family:system-ui,sans-serif;max-width:28rem;margin:4rem auto;padding:0 1rem;color:#1d1d1f}}
.box{{border:1px solid #ccc;border-radius:8px;padding:1.25rem}}code{{background:#f2f2f2;padding:0 .25rem}}
input,button{{font:inherit;padding:.5rem;width:100%;box-sizing:border-box;margin-top:.5rem}}
.err{{color:#b00020}}</style></head><body><div class="box">
<h2>Approve read-only access</h2>
<p><b>{client}</b> asks to read the governed metrics of <b>{server}</b>.</p>
<p>After approval it returns to <code>{redirect}</code>.</p>
<p>It can only read metrics, records and receipts. It cannot change anything.</p>
{message}
<form method="post" action="/login"><input type="hidden" name="request" value="{request}">
<label>Owner password<input type="password" name="password" autocomplete="current-password" autofocus required></label>
<button type="submit">Approve</button></form></div></body></html>"""

HEADERS = {"X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'",
           "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def add_login_routes(server, provider: OwnerPasswordProvider, server_title: str) -> None:
    def page(request_id: str, message: str = "", status: int = 200) -> Response:
        pending = provider.pending.get(request_id)
        if pending is None:
            return HTMLResponse("<p>This login link has expired. Start the connection again from the client.</p>",
                                status_code=400, headers=HEADERS)
        redirect = urlparse(str(pending.params.redirect_uri))
        return HTMLResponse(PAGE.format(
            client=html.escape(pending.client.client_name or pending.client.client_id),
            server=html.escape(server_title), redirect=html.escape(f"{redirect.scheme}://{redirect.netloc}"),
            request=html.escape(request_id), message=message), status_code=status, headers=HEADERS)

    @server.custom_route("/login", methods=["GET"], include_in_schema=False)
    async def login_form(request: Request) -> Response:
        return page(request.query_params.get("request", ""))

    @server.custom_route("/login", methods=["POST"], include_in_schema=False)
    async def login_submit(request: Request) -> Response:
        form = await request.form()
        request_id = str(form.get("request", ""))
        if provider.locked():
            return page(request_id, '<p class="err">Too many wrong passwords. Try again in 15 minutes.</p>', 429)
        try:
            target = provider.approve(request_id, str(form.get("password", "")))
        except AuthorizeError as e:
            return HTMLResponse(f"<p>{html.escape(e.error_description or 'Invalid request')}</p>",
                                status_code=400, headers=HEADERS)
        if target is None:
            return page(request_id, '<p class="err">Wrong password.</p>', 401)
        return RedirectResponse(target, status_code=302, headers=HEADERS)

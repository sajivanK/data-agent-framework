"""Smoke test for the HTTP server: the whole OAuth flow, then the tools, like a remote client.

    .venv\\Scripts\\python.exe -m core.mcp_server.http_smoke --url https://<your-tunnel>

Run it against the tunnel address to test exactly what Claude or ChatGPT will reach.
It reads MCP_OWNER_PASSWORD from .env, registers a test client, approves it on the
login page as you would, exchanges the code with PKCE, and calls the tools with the
token. It also checks that the server refuses: no token, a wrong password, a reused
code, a reused refresh token.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import sys
from urllib.parse import parse_qs, urlparse

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

REDIRECT = "http://127.0.0.1:9/callback"  # never contacted: the test reads the redirect itself


async def run(base: str, password: str) -> int:
    failures = []

    def check(ok: bool, label: str, detail: str = "") -> None:
        print(f"{'PASS' if ok else 'FAIL'} {label}{(': ' + detail) if detail else ''}")
        if not ok:
            failures.append(label)

    async with httpx2.AsyncClient(follow_redirects=False, timeout=30) as http:
        r = await http.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                            headers={"Accept": "application/json, text/event-stream"})
        check(r.status_code == 401 and "resource_metadata" in r.headers.get("www-authenticate", ""),
              "no token is refused", f"HTTP {r.status_code}")

        prm = (await http.get(f"{base}/.well-known/oauth-protected-resource/mcp")).json()
        meta = (await http.get(f"{base}/.well-known/oauth-authorization-server")).json()
        check(bool(prm.get("authorization_servers")) and "registration_endpoint" in meta, "OAuth metadata published",
              f"issuer {meta.get('issuer')}")

        reg = (await http.post(meta["registration_endpoint"], json={
            "client_name": "fm-data http smoke test", "redirect_uris": [REDIRECT],
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            "token_endpoint_auth_method": "none", "scope": "fm.read"})).json()
        client_id = reg.get("client_id")
        check(bool(client_id), "dynamic client registration", client_id or json.dumps(reg)[:200])

        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(12)
        r = await http.get(meta["authorization_endpoint"], params={
            "response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "scope": "fm.read",
            "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
            "resource": f"{base}/mcp"})
        login = r.headers.get("location", "")
        check(r.status_code in (302, 307) and "/login?request=" in login, "authorize sends you to the login page")
        request_id = parse_qs(urlparse(login).query).get("request", [""])[0]

        page = await http.get(login)
        check(page.status_code == 200 and "fm-data http smoke test" in page.text
              and page.headers.get("x-frame-options") == "DENY", "login page names the client, cannot be framed")

        r = await http.post(f"{base}/login", data={"request": request_id, "password": "wrong-" + secrets.token_hex(4)})
        check(r.status_code == 401, "wrong password is refused", f"HTTP {r.status_code}")

        r = await http.post(f"{base}/login", data={"request": request_id, "password": password})
        back = urlparse(r.headers.get("location", ""))
        q = parse_qs(back.query)
        code = q.get("code", [""])[0]
        check(r.status_code == 302 and back.path == "/callback" and q.get("state") == [state] and bool(code),
              "owner password approves, code comes back with the state")

        token_req = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
                     "client_id": client_id, "code_verifier": verifier, "resource": f"{base}/mcp"}
        r = await http.post(meta["token_endpoint"], data={**token_req, "code_verifier": "x" * 50})
        check(r.status_code == 400, "a wrong PKCE verifier is refused", f"HTTP {r.status_code}")
        tokens = (await http.post(meta["token_endpoint"], data=token_req)).json()
        access = tokens.get("access_token")
        check(bool(access) and bool(tokens.get("refresh_token")), "code exchanged for tokens",
              f"expires in {tokens.get('expires_in')}s" if access else json.dumps(tokens)[:200])
        r = await http.post(meta["token_endpoint"], data=token_req)
        check(r.status_code == 400, "a used code cannot be used again", f"HTTP {r.status_code}")

    headers = {"Authorization": f"Bearer {access}"}
    async with httpx2.AsyncClient(headers=headers, timeout=60) as authed:
        async with Client(streamable_http_client(f"{base}/mcp", http_client=authed)) as client:
            tools = (await client.list_tools()).tools
            check(len(tools) == 7 and all(t.annotations and t.annotations.read_only_hint for t in tools),
                  "7 read-only tools over HTTP")
            result = await client.call_tool("get_metric", {"metric": "sla_response_met_rate",
                                                           "filters": {"client": "Zug"}, "period": "last_quarter"})
            data = json.loads(result.content[0].text)
            total = data.get("total", {})
            check(total.get("based_on", 0) > 0 and bool(data.get("receipt")), "get_metric with receipt over HTTP",
                  f"{total.get('value_display')} of {total.get('based_on')}")

    async with httpx2.AsyncClient(follow_redirects=False, timeout=30) as http:
        refreshed = (await http.post(meta["token_endpoint"], data={
            "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id})).json()
        check(bool(refreshed.get("access_token")) and refreshed.get("refresh_token") != tokens["refresh_token"],
              "refresh token gives new, rotated tokens")
        r = await http.post(meta["token_endpoint"], data={
            "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id})
        check(r.status_code == 400, "an old refresh token is refused", f"HTTP {r.status_code}")

    print(f"\n{'All checks pass' if not failures else str(len(failures)) + ' check(s) failed'}")
    return 1 if failures else 0


def main() -> int:
    from core.env import load_env_file

    load_env_file()
    p = argparse.ArgumentParser()
    p.add_argument("--url", default=os.environ.get("MCP_PUBLIC_URL"), help="the server's public address")
    args = p.parse_args()
    if not args.url or not os.environ.get("MCP_OWNER_PASSWORD"):
        print("Give --url (or MCP_PUBLIC_URL) and set MCP_OWNER_PASSWORD in .env", file=sys.stderr)
        return 2
    return asyncio.run(run(re.sub(r"/+$", "", args.url), os.environ["MCP_OWNER_PASSWORD"]))


if __name__ == "__main__":
    sys.exit(main())

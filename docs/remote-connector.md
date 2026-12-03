# Remote access over HTTPS with OAuth (M5.3 part 2)

Claude Desktop uses the server locally over stdio (docs/claude-desktop.md). Web and
mobile clients cannot start a program on your laptop: they connect over HTTPS. This
mode serves the same 7 read-only tools over streamable HTTP, behind a tunnel, and
every request needs an OAuth token that you approve once with the owner password.

Works with: Claude custom connectors (claude.ai web, desktop and mobile) and ChatGPT
developer mode (Business and Enterprise/Edu plans only).

## 1. Owner password (once)

Add a long random password to `.env` (at least 12 characters). To generate one:

```powershell
-join ((48..57) + (65..90) + (97..122) | Get-Random -Count 24 | ForEach-Object {[char]$_})
```

```
MCP_OWNER_PASSWORD=<the generated password>
```

## 2. Start a tunnel (terminal 1)

Install cloudflared once: `winget install --id Cloudflare.cloudflared`

```powershell
cloudflared tunnel --url http://127.0.0.1:8765
```

It prints an address like `https://random-words.trycloudflare.com`. Keep this terminal open.
A quick tunnel gets a new address every time it starts.

## 3. Start the server (terminal 2)

```powershell
.venv\Scripts\python.exe scripts\mcp_server.py --deployment local-alpstein --http --public-url https://random-words.trycloudflare.com
```

The server listens on 127.0.0.1:8765 only and accepts requests only for that address.

## 4. Test through the tunnel (terminal 3)

```powershell
.venv\Scripts\python.exe -m core.mcp_server.http_smoke --url https://random-words.trycloudflare.com
```

Expect `All checks pass` (14 checks: the whole OAuth flow, then the tools).

## 5. Connect Claude

claude.ai: Settings > Connectors > Add custom connector. Server URL:

```
https://random-words.trycloudflare.com/mcp
```

Claude opens the approval page: it names the client and where it returns. Enter the
owner password. The tools then work in claude.ai on web, desktop and mobile.

## What protects it

- OAuth 2.1 with PKCE; clients register themselves, but only the owner password approves one.
- Five wrong passwords lock the login for 15 minutes (for everyone, including you).
- Access tokens last 1 hour, refresh tokens 30 days and rotate on use; all live in memory,
  so restarting the server signs every client out.
- Requests must address the tunnel host (DNS rebinding protection); the login page cannot be framed.
- Behind the token, the same limits as stdio: analytics_reader, read-only transactions,
  30 s per query, governed tools only, no message text or personal data.

While the tunnel runs, the address is public. Stop the tunnel (Ctrl+C) when you are done.
For a fixed address, use a named Cloudflare tunnel on your own domain.

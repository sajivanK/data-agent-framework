# Ask the FM data from Claude Desktop (M5.2)

The MCP server `fm-data` gives Claude seven read-only tools over the governed
metrics (core/semantic). It runs on your computer, started by Claude Desktop, and
reads the analytics database as `analytics_reader`: canonical, marts and
verification only, read-only, 30 s per query. Passwords stay in `.env`.

## 1. Install once

From the repository root (PowerShell):

```powershell
py -m venv .venv
.venv\Scripts\pip install -r requirements-mcp.txt
```

`.env` must contain `ANALYTICS_READER_PASSWORD` (it already does if the database
was set up from `.env.example`). `ANALYTICS_DB_PORT` defaults to 5434.

## 2. Smoke test (before Claude Desktop)

The analytics database must be running (`docker compose up -d`) with data loaded
and `dbt build` done.

```powershell
.venv\Scripts\python.exe -m core.mcp_server.smoke --deployment local-alpstein
```

It first connects to the database directly (`PASS database ...`), then starts the
server exactly as Claude Desktop will, over stdio, and calls every tool. Expect
`All checks pass`. If the database line fails, fix that first: the MCP checks
cannot pass without it.

## 3. Connect Claude Desktop

Claude Desktop: Settings > Developer > Edit Config. That opens
`claude_desktop_config.json`. Add the server (keep any servers already there):

```json
{
  "mcpServers": {
    "fm-data": {
      "command": "D:\\Projects\\data-agent-framework\\.venv\\Scripts\\python.exe",
      "args": [
        "D:\\Projects\\data-agent-framework\\scripts\\mcp_server.py",
        "--deployment",
        "local-alpstein"
      ]
    }
  }
}
```

Quit Claude Desktop completely (also from the system tray) and start it again.
The tools appear under the tools icon of a new chat.

If the server does not appear: Settings > Developer shows its status, and the log
is `%APPDATA%\Claude\logs\mcp-server-fm-data.log`.

## 4. Try it

- How is Bergtal doing on response times this year, month by month?
- Which Zug requests missed the response SLA last quarter? Show me one of them.
- Compare the escalation rate of our three contracts.
- Which kinds of jobs come back most often after we fixed them?
- How many requests are open right now, per client?
- What is our customer satisfaction score? (no metric: Claude should say so)

Every answer should give the count behind the number, the period as resolved,
and the receipt summary (synthetic or real data, as-of time, limits).

## Which data Claude sees

Whatever was loaded last: the synthetic snapshot or the real export. The receipt
says which. To switch, load the other snapshot and run `dbt build`.

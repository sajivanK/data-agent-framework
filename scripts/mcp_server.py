"""Start the MCP server from any working directory (what Claude Desktop runs).

Claude Desktop starts servers with its own working directory, so `python -m` would
not find this repository. This file puts the repository on the import path first.

    <repo>\\.venv\\Scripts\\python.exe <repo>\\scripts\\mcp_server.py --deployment local-alpstein
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.mcp_server.server import main  # noqa: E402

sys.exit(main())

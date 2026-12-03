"""Read the repository's .env file into the environment (only variables not set yet).

Tools started outside docker compose (the MCP server under Claude Desktop) see no
compose environment. They read the same .env the containers use, so no password
ever has to be copied into another config file.
"""

from __future__ import annotations

import os

from core.definitions import REPO_ROOT


def load_env_file() -> None:
    path = REPO_ROOT / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value

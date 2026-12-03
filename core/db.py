"""Connection to the analytics database, configured only through environment variables."""

from __future__ import annotations

import os

import psycopg

# 127.0.0.1, not "localhost": docker-compose publishes the port on 127.0.0.1 only, and
# on Windows "localhost" tries ::1 first, which can hang instead of failing.
DEFAULT_HOST = "127.0.0.1"
CONNECT_TIMEOUT_S = 10


def reader_target() -> str:
    """Where connect_reader() goes, for error messages (never includes the password)."""
    return (f"{os.environ.get('ANALYTICS_READER_USER', 'analytics_reader')}@"
            f"{os.environ.get('ANALYTICS_DB_HOST', DEFAULT_HOST)}:{os.environ.get('ANALYTICS_DB_PORT', '5434')}/"
            f"{os.environ.get('ANALYTICS_DB_NAME', 'analytics')}")


def connect() -> psycopg.Connection:
    missing = [v for v in ("ANALYTICS_DB_PASSWORD",) if not os.environ.get(v)]
    if missing:
        raise RuntimeError(f"Missing environment variables: {', '.join(missing)}")
    return psycopg.connect(
        host=os.environ.get("ANALYTICS_DB_HOST", DEFAULT_HOST),
        port=int(os.environ.get("ANALYTICS_DB_PORT", "5434")),
        dbname=os.environ.get("ANALYTICS_DB_NAME", "analytics"),
        user=os.environ.get("ANALYTICS_DB_USER", "analytics"),
        connect_timeout=CONNECT_TIMEOUT_S,
        password=os.environ["ANALYTICS_DB_PASSWORD"],
        application_name="daf-loader",
        autocommit=False,
    )


def connect_reader() -> psycopg.Connection:
    """Read-only connection as analytics_reader: canonical, marts and verification only.

    For anything that answers questions (the MCP server). The role itself is set to
    read-only transactions with a 30 s statement timeout in the database; the session
    asks for both again, so a misconfigured role cannot loosen them.
    """
    if not os.environ.get("ANALYTICS_READER_PASSWORD"):
        raise RuntimeError("Missing environment variable ANALYTICS_READER_PASSWORD (.env)")
    return psycopg.connect(
        host=os.environ.get("ANALYTICS_DB_HOST", DEFAULT_HOST),
        port=int(os.environ.get("ANALYTICS_DB_PORT", "5434")),
        dbname=os.environ.get("ANALYTICS_DB_NAME", "analytics"),
        user=os.environ.get("ANALYTICS_READER_USER", "analytics_reader"),
        connect_timeout=CONNECT_TIMEOUT_S,
        password=os.environ["ANALYTICS_READER_PASSWORD"],
        application_name="daf-mcp",
        options="-c default_transaction_read_only=on -c statement_timeout=30s",
        autocommit=True,
    )

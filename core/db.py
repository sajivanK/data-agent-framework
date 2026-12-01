"""Connection to the analytics database, configured only through environment variables."""

from __future__ import annotations

import os

import psycopg


def connect() -> psycopg.Connection:
    if not os.environ.get("ANALYTICS_DB_PASSWORD"):
        raise RuntimeError("Missing environment variable ANALYTICS_DB_PASSWORD")
    return psycopg.connect(
        host=os.environ.get("ANALYTICS_DB_HOST", "localhost"),
        port=int(os.environ.get("ANALYTICS_DB_PORT", "5434")),
        dbname=os.environ.get("ANALYTICS_DB_NAME", "analytics"),
        user=os.environ.get("ANALYTICS_DB_USER", "analytics"),
        password=os.environ["ANALYTICS_DB_PASSWORD"],
        application_name="daf-loader",   # shows up in pg_stat_activity, handy for debugging
        autocommit=False,                # we decide when to commit
    )
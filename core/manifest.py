"""Snapshot manifest: what was exported, when, how many rows, and file checksums.

The loader refuses a snapshot whose files do not match their manifest, so a
half-copied or hand-edited snapshot never reaches the analytics database.
"""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

MANIFEST_NAME = "manifest.json"


def sha256_file(path: Path) -> str:
    """Fingerprint of the file's exact bytes, read in 64 KB chunks (works for huge files)."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def count_csv_rows(path: Path) -> int:
    """Data rows, not lines: a quoted value may contain line breaks."""
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        next(reader, None)  # skip the header
        return sum(1 for _ in reader)


def build_manifest(snapshot_dir: Path, deployment: str, sources: dict[str, list[str]],
                   exported_at: datetime | None = None, notes: str | None = None) -> dict:
    """Describe every <source>/<table>.csv in snapshot_dir and write manifest.json."""
    exported_at = exported_at or datetime.now(timezone.utc)
    manifest = {
        "deployment": deployment,
        "exported_at": exported_at.isoformat(timespec="seconds"),
        "notes": notes,
        "sources": {},
    }
    for source, tables in sources.items():
        entry = {}
        for table in tables:
            path = snapshot_dir / source / f"{table}.csv"
            entry[table] = {
                "file": f"{source}/{table}.csv",
                "rows": count_csv_rows(path),
                "sha256": sha256_file(path),
            }
        manifest["sources"][source] = {"tables": entry}
    (snapshot_dir / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def read_manifest(snapshot_dir: Path) -> dict:
    path = snapshot_dir / MANIFEST_NAME
    if not path.is_file():
        raise FileNotFoundError(
            f"No {MANIFEST_NAME} in {snapshot_dir}. Export with scripts/export_snapshot.py first.")
    return json.loads(path.read_text(encoding="utf-8"))
"""Read the real reference data the generator builds on.

The generator never invents clients, buildings, contracts or technicians: it
reads them from a real snapshot. Because synthetic tickets will point at these
rows, the files are checked against the manifest first (row counts and
SHA-256), exactly like the loader does.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

from core.manifest import read_manifest, sha256_file
from packs.fm.generator.config import GeneratorError

# Only reference tables. Operational tables (tickets, runs, ...) are what we generate.
REFERENCE_TABLES = {
    "zammad": [
        "organizations", "users", "groups", "ticket_state_types", "ticket_states",
        "ticket_priorities", "ticket_article_senders", "ticket_article_types",
        "history_types", "history_objects", "history_attributes",
    ],
    "helpdesk": [
        "client_orgs", "buildings", "units", "assets", "technicians", "contracts",
        "contract_coverage", "sla_rules", "documents", "enum_values",
        "contract_calendar_overrides",
    ],
}


@dataclass(frozen=True)
class Reference:
    snapshot_dir: Path
    exported_at: str
    tables: dict[tuple[str, str], list[dict[str, str]]]

    def rows(self, source: str, table: str) -> list[dict[str, str]]:
        return self.tables[(source, table)]

    def enum(self, name: str) -> list[str]:
        """Allowed values of a help desk enum, in their defined order."""
        rows = [r for r in self.rows("helpdesk", "enum_values") if r["enum_name"] == name]
        if not rows:
            raise GeneratorError(f"enum {name!r} not found in helpdesk.enum_values")
        return [r["value"] for r in sorted(rows, key=lambda r: float(r["sort_order"]))]


def load_reference(snapshot_dir: Path, deployment: str) -> Reference:
    manifest = read_manifest(snapshot_dir)
    if manifest.get("deployment") != deployment:
        raise GeneratorError(
            f"reference snapshot belongs to {manifest.get('deployment')!r}, not {deployment!r}")
    if manifest.get("synthetic"):
        raise GeneratorError(
            "reference snapshot is synthetic. Point reference_snapshot at a real export, "
            "otherwise synthetic data would be built on synthetic data")

    tables: dict[tuple[str, str], list[dict[str, str]]] = {}
    for source, names in REFERENCE_TABLES.items():
        listed = manifest["sources"].get(source, {}).get("tables", {})
        for name in names:
            entry = listed.get(name)
            if entry is None:
                raise GeneratorError(f"reference snapshot has no {source}.{name}")
            path = snapshot_dir / entry["file"]
            if sha256_file(path) != entry["sha256"]:
                raise GeneratorError(f"{path} does not match its manifest checksum")
            with path.open(encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))
            if len(rows) != entry["rows"]:
                raise GeneratorError(f"{path} has {len(rows)} rows, manifest says {entry['rows']}")
            tables[(source, name)] = rows

    return Reference(snapshot_dir, manifest["exported_at"], tables)

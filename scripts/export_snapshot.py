"""Export a read-only snapshot of every source in a deployment to CSV files.

Runs on the host, because it reaches the source databases through `docker exec`:

    py scripts/export_snapshot.py --deployment local-alpstein --dry-run
    py scripts/export_snapshot.py --deployment local-alpstein

Output: deployments/<name>/snapshot/<source>/<table>.csv plus manifest.json.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

# Make `core` importable when running this file directly.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.definitions import build_export_query, load_deployment  # noqa: E402
from core.manifest import build_manifest  # noqa: E402


def docker_copy(container: str, user: str, database: str, query: str) -> bytes:
    """Run COPY (query) TO STDOUT inside the container and return the CSV bytes."""
    cmd = [
        "docker", "exec", "-e", "PGCLIENTENCODING=UTF8", container,
        "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", database,
        "-c", f"COPY ({query}) TO STDOUT WITH (FORMAT csv, HEADER true)",
    ]
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode("utf-8", "replace").strip() or "docker exec failed")
    return result.stdout


def container_running(name: str) -> bool:
    result = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", name],
                            capture_output=True, text=True)
    return result.returncode == 0 and result.stdout.strip() == "true"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--deployment", required=True)
    parser.add_argument("--out", help="output directory (default: deployments/<name>/snapshot)")
    parser.add_argument("--dry-run", action="store_true", help="print the queries, export nothing")
    args = parser.parse_args()

    dep = load_deployment(args.deployment)
    out = Path(args.out) if args.out else dep.default_snapshot_dir
    placeholders = dep.placeholders()

    if not args.dry_run and shutil.which("docker") is None:
        print("docker not found on PATH", file=sys.stderr)
        return 1

    started = datetime.now(timezone.utc)   # recorded as the snapshot time
    exported: dict[str, list[str]] = {}
    for key, source in dep.sources.items():
        snap = source.snapshot
        if snap.get("method") != "docker_exec":
            print(f"Skipping source {key}: snapshot method {snap.get('method')!r} is not docker_exec")
            continue
        if not args.dry_run and not container_running(snap["container"]):
            print(f"Container {snap['container']} is not running (source {key}).", file=sys.stderr)
            return 1

        print(f"Source {key} ({source.connector.name}) from {snap['container']}/{snap['database']}")
        (out / key).mkdir(parents=True, exist_ok=True)
        exported[key] = []
        for tname, table in source.connector.tables.items():
            query = build_export_query(table, placeholders)
            if args.dry_run:
                print(f"  {tname}: {query}")
                continue
            try:
                data = docker_copy(snap["container"], snap["user"], snap["database"], query)
            except RuntimeError as e:
                print(f"  {tname}: FAILED\n    {e}\n    query: {query}", file=sys.stderr)
                return 1
            (out / key / f"{tname}.csv").write_bytes(data)   # bytes as-is: no encoding surprises
            exported[key].append(tname)
            print(f"  {tname:<28} ok")

    if args.dry_run:
        return 0
    manifest = build_manifest(out, dep.name, exported, exported_at=started,
                              notes="exported with scripts/export_snapshot.py")
    total = sum(t["rows"] for s in manifest["sources"].values() for t in s["tables"].values())
    print(f"Wrote {out / 'manifest.json'}: {total} rows across "
          f"{sum(len(s['tables']) for s in manifest['sources'].values())} tables")
    return 0


if __name__ == "__main__":
    sys.exit(main())
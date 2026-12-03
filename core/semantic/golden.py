"""Golden questions: the semantic layer against independent oracle queries.

Each case in deployments/<name>/golden.yaml calls get_metric exactly as a model
would, then checks the answer against an oracle SQL written separately, straight
from the canonical tables with its own joins. Also checks resolved filters and
periods, expected errors, the limits counted in the selection, and that every
vocabulary key exists in the data.
"""

from __future__ import annotations

from decimal import Decimal

import yaml

from core.definitions import REPO_ROOT
from core.semantic.catalog import load_catalog
from core.semantic.engine import SemanticError, dimension_values, get_metric, list_records

TOLERANCE = 1e-9


def _num(v):
    if v is None:
        return None
    return float(v) if isinstance(v, (Decimal, float)) else v


def _same(a, b) -> bool:
    a, b = _num(a), _num(b)
    if isinstance(a, float) or isinstance(b, float):
        return a is not None and b is not None and abs(float(a) - float(b)) <= TOLERANCE
    return a == b


def _oracle(conn, query: str) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(query)
        return cur.fetchall()


def check_case(conn, catalog, case: dict) -> list[str]:
    """Problems found for one case (empty: it passes)."""
    call, expect = case["call"], case.get("expect") or {}
    tool = call.get("tool", "get_metric")
    try:
        if tool == "list_records":
            result = list_records(conn, catalog, call["metric"], call.get("filters"), call.get("period"),
                                  call.get("which", "all"))
        else:
            result = get_metric(conn, catalog, call["metric"], call.get("filters"), call.get("period"),
                                call.get("group_by"))
    except SemanticError as e:
        if expect.get("error") == e.code:
            return []
        return [f"error {e.code}: {e.message}"]
    if expect.get("error"):
        return [f"expected error {expect['error']}, got an answer"]

    problems = []
    for dim, values in (expect.get("filters") or {}).items():
        got = next((f["values"] for f in result["filters"] if f["dimension"] == dim), None)
        if got != values:
            problems.append(f"filter {dim}: resolved to {got}, expected {values}")
    if "period" in expect:
        got = [result["period"]["start"], result["period"]["end"]] if result["period"] else None
        if got != expect["period"]:
            problems.append(f"period: {got}, expected {expect['period']}")
    for lid, query in (expect.get("limits") or {}).items():
        want = _oracle(conn, query)[0][0]
        got = result["total"]["limits"].get(lid, 0)
        if want != got:
            problems.append(f"limit {lid}: {got}, oracle {want}")

    if tool == "list_records":
        want = _oracle(conn, case["oracle"])[0][0]
        if not want and not case.get("allow_empty"):
            problems.append("the oracle finds no records: 0 = 0 proves nothing")
        if result["count"] != want:
            problems.append(f"{result['count']} records, oracle {want}")
        if len(result["records"]) != min(want, 25):
            problems.append(f"{len(result['records'])} records listed, expected {min(want, 25)}")
        return problems

    if case.get("oracle"):
        rows = _oracle(conn, case["oracle"])
        empty = not rows or all(not r[-1] for r in rows)
        if empty and not case.get("allow_empty"):
            problems.append("the oracle finds no records: 0 = 0 proves nothing "
                            "(set allow_empty: true if empty is the point)")
        groups = result["group_by"]
        got = ([tuple([r.get(g) for g in groups] + [r["value"], r["based_on"]]) for r in result["rows"]]
               if groups else [(result["total"]["value"], result["total"]["based_on"])])
        if len(got) != len(rows):
            problems.append(f"{len(got)} rows, oracle {len(rows)}")
        for g, o in zip(got, rows):
            if len(g) != len(o) or not all(_same(x, y) for x, y in zip(g, o)):
                problems.append(f"row {g} != oracle {tuple(_num(x) for x in o)}")
                break
    return problems


def check_vocabulary(conn, catalog) -> list[str]:
    """Every vocabulary key for a data-driven dimension must exist in the data."""
    problems = []
    for dim_name in ("client", "building", "contract", "region"):
        aliases = catalog.value_aliases.get(dim_name)
        if not aliases:
            continue
        dim = catalog.dimensions[dim_name]
        table = next(t for t in catalog.tables.values() if dim_name in t.dimensions)
        known = dimension_values(conn, catalog, table.key, dim)
        for target in sorted(set(aliases.values())):
            if target not in known:
                problems.append(f"vocabulary: {dim_name} {target!r} is not in the data "
                                f"(known: {', '.join(sorted(known))})")
    return problems


def run_golden(conn, deployment: str) -> int:
    catalog = load_catalog(deployment)
    path = REPO_ROOT / "deployments" / deployment / "golden.yaml"
    cases = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("cases") or []
    vocabulary_problems = check_vocabulary(conn, catalog)
    for problem in vocabulary_problems:
        print(f"FAIL {problem}")
    failed = 0
    for case in cases:
        problems = check_case(conn, catalog, case)
        conn.rollback()
        status = "PASS" if not problems else "FAIL"
        print(f"{status} {case['id']:<34} {case['question']}")
        for p in problems:
            print(f"       {p}")
        failed += bool(problems)
    print(f"\n{len(cases) - failed} of {len(cases)} golden questions pass"
          + (f", {len(vocabulary_problems)} vocabulary problem(s)" if vocabulary_problems else ""))
    return 1 if failed or vocabulary_problems else 0

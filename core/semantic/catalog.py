"""The semantic layer's catalog: metrics, tables, dimensions and vocabulary.

Read from the pack (packs/<pack>/metrics.yaml, packs/<pack>/vocabulary.yaml) and
the deployment (deployments/<name>/vocabulary.yaml). Everything that can end up
in SQL text is checked here once: relations and columns must be plain
identifiers, expressions come only from these reviewed files. Values a user
gives never become SQL text (see engine.py).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from core.definitions import REPO_ROOT, load_deployment

IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")
RELATION = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")
KINDS = {"flow", "snapshot"}
TIME_GRAINS = {"day", "week", "month", "quarter", "year"}


class CatalogError(ValueError):
    """The catalog files are wrong. A configuration error, never a user error."""


def normalize(text: str) -> str:
    """Matching key: lower case, German umlauts as ae/oe/ue, no other accents,
    spaces, hyphens and underscores alike. 'Lüftung' and 'Lueftung' match."""
    text = str(text).strip().lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        text = text.replace(a, b)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[\s_\-]+", " ", text).strip()


@dataclass(frozen=True)
class Dimension:
    name: str
    column: str
    label_column: str | None
    description: str


@dataclass(frozen=True)
class Table:
    key: str
    relation: str
    time_column: str
    dimensions: tuple[str, ...]
    limits: dict[str, tuple[str, str]]      # id -> (label, SQL condition)
    record_columns: tuple[str, ...]         # what list_records shows per record


@dataclass(frozen=True)
class Metric:
    id: str
    version: str
    label: str
    unit: str
    kind: str                     # flow or snapshot
    table: str
    population: str
    condition: str | None         # ratio metrics: the row condition counted in the numerator
    value: str | None             # everything else
    formula: str

    @property
    def is_ratio(self) -> bool:
        return self.condition is not None

    @property
    def numerator(self) -> str | None:
        return f"count(*) filter (where {self.condition})" if self.condition else None


@dataclass
class Catalog:
    deployment: str
    settings: dict
    tables: dict[str, Table]
    dimensions: dict[str, Dimension]
    metrics: dict[str, Metric]
    metric_aliases: dict[str, str] = field(default_factory=dict)          # normalized text -> metric id
    value_aliases: dict[str, dict[str, str]] = field(default_factory=dict)  # dim -> normalized alias -> canonical value
    problems: list[str] = field(default_factory=list)                     # e.g. vocabulary keys not found in data

    def table_of(self, metric: Metric) -> Table:
        return self.tables[metric.table]


def _read(path: Path) -> dict:
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _ident(value: str, where: str) -> str:
    if not isinstance(value, str) or not IDENT.match(value):
        raise CatalogError(f"{where}: {value!r} is not a plain column name")
    return value


def _expr(value, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{where}: needs a SQL expression")
    if ";" in value or "--" in value:
        raise CatalogError(f"{where}: an expression must not contain ';' or '--'")
    return value.strip()


def load_catalog(deployment_name: str) -> Catalog:
    deployment = load_deployment(deployment_name)
    pack = deployment.raw["pack"]
    pack_dir = REPO_ROOT / "packs" / pack
    data = _read(pack_dir / "metrics.yaml")
    if not data.get("metrics"):
        raise CatalogError(f"packs/{pack}/metrics.yaml has no metrics")

    settings = {"min_sample": 20, "max_groups": 60, **(data.get("settings") or {})}

    grains = set(data.get("time_grains") or [])
    if not grains <= TIME_GRAINS:
        raise CatalogError(f"time_grains: only {sorted(TIME_GRAINS)}")

    dimensions: dict[str, Dimension] = {}
    for name, d in (data.get("dimensions") or {}).items():
        where = f"metrics.yaml dimensions.{name}"
        _ident(name, where)
        if name in TIME_GRAINS:
            raise CatalogError(f"{where}: the name is a time grain")
        dimensions[name] = Dimension(name, _ident(d.get("column"), where),
                                     _ident(d["label_column"], where) if d.get("label_column") else None,
                                     str(d.get("description") or ""))

    tables: dict[str, Table] = {}
    for key, t in (data.get("tables") or {}).items():
        where = f"metrics.yaml tables.{key}"
        relation = t.get("relation")
        if not isinstance(relation, str) or not RELATION.match(relation):
            raise CatalogError(f"{where}: relation must be schema.table")
        dims = tuple(t.get("dimensions") or [])
        unknown = [d for d in dims if d not in dimensions]
        if unknown:
            raise CatalogError(f"{where}: unknown dimensions {unknown}")
        limits = {}
        for lid, lim in (t.get("limits") or {}).items():
            _ident(lid, f"{where}.limits")
            limits[lid] = (str(lim["label"]), _expr(lim.get("condition"), f"{where}.limits.{lid}"))
        record_columns = tuple(_ident(c, f"{where}.record_columns") for c in (t.get("record_columns") or []))
        if not record_columns:
            raise CatalogError(f"{where}: record_columns is required")
        tables[key] = Table(key, relation, _ident(t.get("time_column"), where), dims, limits, record_columns)

    metrics: dict[str, Metric] = {}
    for mid, m in data["metrics"].items():
        where = f"metrics.yaml metrics.{mid}"
        q = m.get("query")
        if not q:
            raise CatalogError(f"{where}: no query block")
        if q.get("table") not in tables:
            raise CatalogError(f"{where}: query.table must be one of {sorted(tables)}")
        if q.get("kind") not in KINDS:
            raise CatalogError(f"{where}: query.kind must be flow or snapshot")
        if bool(q.get("condition")) == bool(q.get("value")):
            raise CatalogError(f"{where}: give exactly one of query.condition, query.value")
        metrics[mid] = Metric(
            id=mid, version=str(m["version"]), label=str(m["label"]), unit=str(m["unit"]),
            kind=q["kind"], table=q["table"], population=_expr(q.get("population"), f"{where}.population"),
            condition=_expr(q["condition"], f"{where}.condition") if q.get("condition") else None,
            value=_expr(q["value"], f"{where}.value") if q.get("value") else None,
            formula=" ".join(str(m.get("formula") or "").split()))

    catalog = Catalog(deployment_name, settings, tables, dimensions, metrics)

    # Vocabulary: pack first, then the deployment (which may add to it).
    for path in (pack_dir / "vocabulary.yaml",
                 REPO_ROOT / "deployments" / deployment_name / "vocabulary.yaml"):
        vocab = _read(path)
        for mid, words in (vocab.get("metrics") or {}).items():
            if mid not in metrics:
                raise CatalogError(f"{path.name}: metrics.{mid} is not a metric")
            for w in words:
                catalog.metric_aliases[normalize(w)] = mid
        for dim, values in (vocab.get("values") or {}).items():
            if dim not in dimensions:
                raise CatalogError(f"{path.name}: values.{dim} is not a dimension")
            target = catalog.value_aliases.setdefault(dim, {})
            for canonical, words in values.items():
                for w in words:
                    key = normalize(w)
                    if key in target and target[key] != str(canonical):
                        raise CatalogError(f"{path.name}: {w!r} means both {target[key]} and {canonical} "
                                           f"for {dim}")
                    target[key] = str(canonical)
    for mid, metric in metrics.items():
        catalog.metric_aliases.setdefault(normalize(mid), mid)
        catalog.metric_aliases.setdefault(normalize(metric.label), mid)
    return catalog

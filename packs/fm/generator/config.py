"""Load synthetic.yaml and check it, first on its own, then against real data.

Every number in synthetic.yaml is an input to a simulation. A typo there
(a category that does not exist, shares that do not add up) would not crash
anything; it would quietly produce wrong data. So the checks here are strict,
and each error says exactly what to fix.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml

from core.definitions import REPO_ROOT


class GeneratorError(Exception):
    """A problem the user must fix before the generator can run."""


REQUIRED_KEYS = (
    "seed", "period", "reference_snapshot", "output_dir", "volume",
    "weekday_weights", "arrival_hours", "category_weights", "requires_asset",
    "seasonality", "urgency_weights", "urgency_overrides", "urgency_night_factor",
    "intake", "agent", "handling",
    "weak_spots", "zammad_behaviour", "targets",
)
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun",
          "jul", "aug", "sep", "oct", "nov", "dec")


def config_path(deployment: str) -> Path:
    return REPO_ROOT / "deployments" / deployment / "synthetic.yaml"


def load_config(deployment: str) -> dict:
    path = config_path(deployment)
    if not path.is_file():
        raise GeneratorError(f"no synthetic config for deployment {deployment!r}: {path}")
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise GeneratorError(f"{path} is empty or not a mapping")
    _check_shape(cfg)
    return cfg


# ---------------------------------------------------------------------------
# Checks that need only the file itself
# ---------------------------------------------------------------------------

def _share(value, where: str) -> None:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1:
        raise GeneratorError(f"{where} must be a number between 0 and 1, got {value!r}")


def _weights(mapping, where: str) -> None:
    if not isinstance(mapping, dict) or not mapping:
        raise GeneratorError(f"{where} must be a non-empty mapping")
    for key, value in mapping.items():
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
            raise GeneratorError(f"{where}.{key} must be a number >= 0, got {value!r}")
    if sum(mapping.values()) <= 0:
        raise GeneratorError(f"{where} must have at least one weight above 0")


def _sums_to_one(values, where: str) -> None:
    total = sum(values)
    if abs(total - 1.0) > 1e-9:
        raise GeneratorError(f"{where} must add up to 1.0, they add up to {total}")


def _check_shape(cfg: dict) -> None:
    missing = [k for k in REQUIRED_KEYS if k not in cfg]
    if missing:
        raise GeneratorError(f"synthetic.yaml is missing: {', '.join(missing)}")

    if not isinstance(cfg["seed"], int) or isinstance(cfg["seed"], bool):
        raise GeneratorError("seed must be a whole number")

    start, end = cfg["period"].get("start"), cfg["period"].get("end")
    if not isinstance(start, date) or not isinstance(end, date):
        raise GeneratorError("period.start and period.end must be dates (YYYY-MM-DD)")
    if start > end:
        raise GeneratorError(f"period.start {start} is after period.end {end}")

    if set(cfg["weekday_weights"]) != set(WEEKDAYS):
        raise GeneratorError(f"weekday_weights needs exactly: {', '.join(WEEKDAYS)}")
    _weights(cfg["weekday_weights"], "weekday_weights")

    _sums_to_one([b["share"] for b in cfg["arrival_hours"].values()], "arrival_hours shares")

    _weights(cfg["category_weights"], "category_weights")
    for name, curve in cfg["seasonality"].items():
        if name == "default":
            continue
        if set(curve) != set(MONTHS):
            raise GeneratorError(f"seasonality.{name} needs all 12 months: {', '.join(MONTHS)}")
        _weights(curve, f"seasonality.{name}")

    _weights(cfg["urgency_weights"], "urgency_weights")
    for name, override in cfg["urgency_overrides"].items():
        weights = {k: v for k, v in override.items() if k != "months"}
        _weights(weights, f"urgency_overrides.{name}")
        if set(weights) != set(cfg["urgency_weights"]):
            raise GeneratorError(f"urgency_overrides.{name} must use the same urgencies as urgency_weights")
        months = override.get("months", list(range(1, 13)))
        if not months or any(m not in range(1, 13) for m in months):
            raise GeneratorError(f"urgency_overrides.{name}.months must be month numbers 1 to 12")
    for key, value in cfg["urgency_night_factor"].items():
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
            raise GeneratorError(f"urgency_night_factor.{key} must be a number above 0")

    for key in ("unknown_sender", "not_a_request", "duplicate"):
        _share(cfg["intake"][key], f"intake.{key}")
    for key, value in cfg["agent"].items():
        if key.endswith("_share"):
            _share(value, f"agent.{key}")
    _sums_to_one([m["share"] for m in cfg["agent"]["models"].values()], "agent.models shares")

    handling = cfg["handling"]
    _share(handling["on_hold_share"], "handling.on_hold_share")
    for key, value in handling["reopen_rate"].items():
        _share(value, f"handling.reopen_rate.{key}")


# ---------------------------------------------------------------------------
# Checks against the real reference data
# ---------------------------------------------------------------------------

def check_against_reference(cfg: dict, ref) -> None:
    """Every name in synthetic.yaml must exist in the real data, and nothing may be left out."""
    categories = set(ref.enum("fm_category"))
    urgencies = set(ref.enum("urgency_level"))
    tiers = set(ref.enum("contract_tier"))
    unit_types = set(ref.enum("unit_type"))
    groups = {g["name"] for g in ref.rows("zammad", "groups")}
    codes = {b["code"] for b in ref.rows("helpdesk", "buildings")}
    regions = {b["region"] for b in ref.rows("helpdesk", "buildings")}

    def same(keys, allowed, where):
        keys = set(keys)
        if keys != allowed:
            parts = []
            if keys - allowed:
                parts.append(f"unknown: {', '.join(sorted(keys - allowed))}")
            if allowed - keys:
                parts.append(f"missing: {', '.join(sorted(allowed - keys))}")
            raise GeneratorError(f"{where} does not match the real data ({'; '.join(parts)})")

    def subset(keys, allowed, where):
        unknown = set(keys) - set(allowed)
        if unknown:
            raise GeneratorError(f"{where} has values the real data does not have: {', '.join(sorted(unknown))}")

    same(cfg["category_weights"], categories, "category_weights")
    same(cfg["handling"]["resolution_median_hours"], categories, "handling.resolution_median_hours")
    subset(cfg["seasonality"], categories | {"default"}, "seasonality")
    subset(cfg["handling"]["reopen_rate"], categories | {"default"}, "handling.reopen_rate")
    subset(cfg["urgency_overrides"], categories, "urgency_overrides")
    subset(cfg["requires_asset"], categories, "requires_asset")
    subset(cfg["urgency_night_factor"], urgencies, "urgency_night_factor")
    same(cfg["urgency_weights"], urgencies, "urgency_weights")
    same(cfg["handling"]["tier_speed"], tiers, "handling.tier_speed")
    subset(cfg["volume"]["requests_per_unit_per_year"], unit_types, "volume.requests_per_unit_per_year")
    subset(set(cfg["handling"]["first_response_median_min"]) - {"emergency"}, groups,
           "handling.first_response_median_min (Zammad groups)")

    for spot in cfg["weak_spots"]:
        match, name = spot["match"], spot["name"]
        if "building" in match:
            subset([match["building"]], codes, f"weak_spots.{name}.building")
        if "region" in match:
            subset([match["region"]], regions, f"weak_spots.{name}.region")
        if "category" in match:
            subset([match["category"]], categories, f"weak_spots.{name}.category")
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
    "intake", "agent", "technician_slots", "handling", "approvals", "dispatcher_user_ids",
    "weak_spots", "zammad_behaviour", "sanity_ranges",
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


def _range(value, where: str) -> None:
    ok = (isinstance(value, list) and len(value) == 2
          and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)
          and 0 <= value[0] <= value[1])
    if not ok:
        raise GeneratorError(f"{where} must be [low, high] with 0 <= low <= high, got {value!r}")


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

    for key in ("unknown_sender", "unit_unclear", "not_a_request", "duplicate"):
        _share(cfg["intake"][key], f"intake.{key}")
    agent = cfg["agent"]
    for key, value in agent.items():
        if key.endswith("_share"):
            _share(value, f"agent.{key}")
    _range(agent["run_start_delay_seconds"], "agent.run_start_delay_seconds")
    for key in ("confident", "low"):
        _range(agent["confidence"][key], f"agent.confidence.{key}")
        _share(agent["confidence"][key][1], f"agent.confidence.{key} upper end")
    for model in ("small_model", "large_model"):
        for key, value in agent[model].items():
            if key != "name":
                _range(value, f"agent.{model}.{key}")
    if not isinstance(agent.get("current_behaviour_from"), date):
        raise GeneratorError("agent.current_behaviour_from must be a date (YYYY-MM-DD)")
    for key in ("failed_prompt_tokens", "failed_completion_tokens", "failed_cost_microusd"):
        if key not in agent["small_model"]:
            raise GeneratorError(f"agent.small_model.{key} is missing")
    _range(cfg["zammad_behaviour"]["article_offset_ms"], "zammad_behaviour.article_offset_ms")

    grid = cfg["technician_slots"]
    if not grid["hours_local"] or any(h not in range(24) for h in grid["hours_local"]):
        raise GeneratorError("technician_slots.hours_local must be hours 0 to 23")
    for key in ("weekdays_only", "skip_public_holidays"):
        if not isinstance(grid[key], bool):
            raise GeneratorError(f"technician_slots.{key} must be true or false")

    handling = cfg["handling"]
    _share(handling["on_hold_share"], "handling.on_hold_share")
    for key, value in handling["reopen_rate"].items():
        _share(value, f"handling.reopen_rate.{key}")
    for key in ("auto_close_delay_minutes", "reopen_after_days",
                "rejected_close_minutes", "duplicate_delay_minutes"):
        _range(handling[key], f"handling.{key}")
    for key in ("response_spread", "resolution_spread", "reopen_resolution_factor"):
        if not isinstance(handling[key], (int, float)) or handling[key] <= 0:
            raise GeneratorError(f"handling.{key} must be a number above 0")

    _range(cfg["approvals"]["decision_minutes_before_reply"], "approvals.decision_minutes_before_reply")
    if "default" not in cfg["approvals"]["outcomes"]:
        raise GeneratorError("approvals.outcomes needs a default")
    for key, outcome in cfg["approvals"]["outcomes"].items():
        if set(outcome) - {"approved", "edited", "rejected"}:
            raise GeneratorError(f"approvals.outcomes.{key}: only approved, edited, rejected")
        _sums_to_one(outcome.values(), f"approvals.outcomes.{key}")

    ids = cfg["dispatcher_user_ids"]
    if not ids or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise GeneratorError("dispatcher_user_ids must be a list of whole numbers")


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

    from packs.fm.generator.agent_facts import REASON_ORDER
    subset(set(cfg["approvals"]["outcomes"]) - {"default"}, set(REASON_ORDER), "approvals.outcomes")
    if set(ref.enum("approval_status")) != {"pending", "approved", "edited", "rejected"}:
        raise GeneratorError(f"approval_status values changed in the help desk: "
                             f"{ref.enum('approval_status')}. Update the generator first")

    for spot in cfg["weak_spots"]:
        match, name = spot["match"], spot["name"]
        if "building" in match:
            subset([match["building"]], codes, f"weak_spots.{name}.building")
        if "region" in match:
            subset([match["region"]], regions, f"weak_spots.{name}.region")
        if "category" in match:
            subset([match["category"]], categories, f"weak_spots.{name}.category")

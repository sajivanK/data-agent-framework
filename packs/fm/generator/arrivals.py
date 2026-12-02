"""Arrivals: which requests come in, when, where, and what they are about.

This is the first half of the simulation. It decides only the facts a
tenant creates by reporting a problem: the time, the building and unit, the
category and the urgency. What the agent and the people do with a request
comes later (lifecycle.py).

How it works, per building:

  1. The building's contract decides the window: no contract, no requests.
  2. The yearly volume comes from synthetic.yaml: requests per unit per year
     for each unit type, plus building requests per month (common areas,
     technical rooms, building systems).
  3. Each day gets an expected number of requests: the yearly volume spread
     over the year, scaled by the weekday weight and the month's season
     factor. The actual number is drawn from a Poisson distribution, the
     standard model for independent events like "a tap starts leaking".
  4. Each request gets a time of day, a category (weights times the month's
     seasonality) and an urgency (weights, category overrides, night factor).

Seasonality curves are normalised to an average of 1.0, so they move volume
between months without changing the yearly total, which stays at the
sourced rate (3.3 requests per apartment per year).

Every building has its own random stream, seeded from the seed and the
building code. Adding a building later does not reshuffle the others.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from packs.fm.generator.config import MONTHS, WEEKDAYS, GeneratorError

LOCAL = ZoneInfo("Europe/Zurich")
BUILDING_LEVEL_UNIT_TYPES = ("common_area", "technical_room")


@dataclass(frozen=True)
class Arrival:
    received_at: datetime          # UTC
    building_code: str
    unit_number: str | None        # None: about the building, no specific unit
    unit_type: str | None
    category: str                  # help desk fm_category
    urgency: str                   # help desk urgency_level
    arrival_window: str            # business, evening or night
    contract_number: str
    tier: str
    canton: str
    region: str


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _poisson(rng: random.Random, lam: float) -> int:
    """Knuth's method. Fine for the small daily rates we have (well below 1)."""
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def _pick(rng: random.Random, weights: dict[str, float]) -> str:
    keys = sorted(weights)  # sorted: same order every run, so same result
    return rng.choices(keys, weights=[weights[k] for k in keys])[0]


def _days(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def _normalised_seasonality(cfg: dict, categories: list[str]) -> dict[str, dict[int, float]]:
    """Month factor per category, scaled so each curve averages exactly 1.0."""
    curves = {}
    for cat in categories:
        curve = cfg["seasonality"].get(cat)
        if curve is None:
            curves[cat] = {m: 1.0 for m in range(1, 13)}
            continue
        mean = sum(curve.values()) / 12
        curves[cat] = {i + 1: curve[name] / mean for i, name in enumerate(MONTHS)}
    return curves


# ---------------------------------------------------------------------------
# Per building
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _Site:
    code: str
    canton: str
    region: str
    contract: dict
    window: tuple[date, date]
    units: list[dict]              # units reported by tenants, with their yearly rate
    building_units: list[dict]     # common areas and technical rooms
    unit_rate: float               # requests per year from units
    building_rate: float           # requests per year about the building
    categories: list[str]          # categories possible in this building


def build_sites(cfg: dict, ref) -> list[_Site]:
    period_start, period_end = cfg["period"]["start"], cfg["period"]["end"]
    rates = cfg["volume"]["requests_per_unit_per_year"]
    building_rate = cfg["volume"]["building_requests_per_month"] * 12

    contracts_by_org: dict[str, list[dict]] = {}
    for c in ref.rows("helpdesk", "contracts"):
        if c["status"] == "active":
            contracts_by_org.setdefault(c["client_org_id"], []).append(c)

    asset_categories: dict[str, set[str]] = {}
    for a in ref.rows("helpdesk", "assets"):
        asset_categories.setdefault(a["building_id"], set()).add(a["category"])

    units_by_building: dict[str, list[dict]] = {}
    for u in ref.rows("helpdesk", "units"):
        units_by_building.setdefault(u["building_id"], []).append(u)

    all_categories = sorted(cfg["category_weights"])
    sites = []
    for b in sorted(ref.rows("helpdesk", "buildings"), key=lambda r: r["code"]):
        contracts = contracts_by_org.get(b["client_org_id"], [])
        if not contracts:
            continue  # no active contract, no service, no requests
        if len(contracts) > 1:
            raise GeneratorError(f"building {b['code']}: more than one active contract, "
                                 "the generator does not know which one applies")
        contract = contracts[0]
        start = max(period_start, date.fromisoformat(contract["valid_from"]))
        end = period_end
        if contract["valid_to"]:
            end = min(end, date.fromisoformat(contract["valid_to"]))
        if start > end:
            continue

        units = units_by_building.get(b["id"], [])
        tenant_units = [u for u in units if u["type"] in rates]
        building_units = [u for u in units if u["type"] in BUILDING_LEVEL_UNIT_TYPES]
        has = asset_categories.get(b["id"], set())
        categories = [c for c in all_categories
                      if c not in cfg["requires_asset"] or c in has]

        sites.append(_Site(
            code=b["code"], canton=b["canton"], region=b["region"], contract=contract,
            window=(start, end), units=tenant_units, building_units=building_units,
            unit_rate=sum(rates[u["type"]] for u in tenant_units),
            building_rate=building_rate, categories=categories,
        ))
    return sites


def _arrival_time(rng: random.Random, day: date, cfg: dict) -> tuple[datetime, str]:
    windows = {name: w["share"] for name, w in cfg["arrival_hours"].items()}
    name = _pick(rng, windows)
    first, last = cfg["arrival_hours"][name]["hours"]
    length = (last - first) % 24 or 24            # night wraps past midnight: 23 to 7 is 8 hours
    minute = rng.randrange(length * 60)
    second = rng.randrange(60)
    local = datetime.combine(day, time(first), tzinfo=LOCAL) + timedelta(minutes=minute, seconds=second)
    # Adding a timedelta to an aware datetime keeps wall-clock time, so a night arrival
    # that lands in the hour skipped by the spring clock change becomes a real time
    # one hour later after the UTC conversion. Rare and harmless.
    return local.astimezone(timezone.utc), name


def _urgency(rng: random.Random, cfg: dict, category: str, month: int, window: str) -> str:
    weights = dict(cfg["urgency_weights"])
    override = cfg["urgency_overrides"].get(category)
    if override and month in override.get("months", range(1, 13)):
        weights = {k: v for k, v in override.items() if k != "months"}
    if window == "night":
        for key, factor in cfg["urgency_night_factor"].items():
            weights[key] = weights[key] * factor
    return _pick(rng, weights)


class _Rates:
    """The expected number of requests for a building on a day, and the month's category mix."""

    def __init__(self, cfg: dict):
        weekday_mean = sum(cfg["weekday_weights"].values()) / 7
        self.weekday = {i: cfg["weekday_weights"][n] / weekday_mean for i, n in enumerate(WEEKDAYS)}
        self.season = _normalised_seasonality(cfg, sorted(cfg["category_weights"]))
        self.weights = cfg["category_weights"]

    def month_weights(self, site: _Site, month: int) -> dict[str, float]:
        return {c: self.weights[c] * self.season[c][month] for c in site.categories}

    def daily(self, site: _Site, day: date) -> float:
        month_factor = (sum(self.month_weights(site, day.month).values())
                        / sum(self.weights[c] for c in site.categories))
        return (site.unit_rate + site.building_rate) / 365 * self.weekday[day.weekday()] * month_factor


def expected_counts(cfg: dict, ref) -> dict[str, float]:
    """Expected requests per building over its window. The actual count is Poisson
    around this number, so about 95% of runs land within 2 x sqrt(expected) of it."""
    rates = _Rates(cfg)
    return {site.code: sum(rates.daily(site, d) for d in _days(*site.window))
            for site in build_sites(cfg, ref)}


def generate_arrivals(cfg: dict, ref) -> list[Arrival]:
    rates = _Rates(cfg)

    arrivals: list[Arrival] = []
    for site in build_sites(cfg, ref):
        rng = random.Random(f"{cfg['seed']}:{site.code}")
        unit_weights = {u["unit_number"]: cfg["volume"]["requests_per_unit_per_year"][u["type"]]
                        for u in site.units}
        units = {u["unit_number"]: u for u in site.units}

        for day in _days(*site.window):
            month_weights = rates.month_weights(site, day.month)
            for _ in range(_poisson(rng, rates.daily(site, day))):
                received_at, window = _arrival_time(rng, day, cfg)
                # Zammad stores milliseconds. Drawn from its own stream, so the main
                # stream (and every count above) stays the same.
                received_at += timedelta(milliseconds=random.Random(
                    f"{cfg['seed']}:ms:{site.code}:{received_at.isoformat()}").randrange(1000))
                category = _pick(rng, month_weights)
                urgency = _urgency(rng, cfg, category, day.month, window)

                # From a tenant's unit, or about the building itself?
                if site.units and rng.random() < site.unit_rate / (site.unit_rate + site.building_rate):
                    unit = units[_pick(rng, unit_weights)]
                elif site.building_units:
                    unit = rng.choice(site.building_units)
                else:
                    unit = None

                arrivals.append(Arrival(
                    received_at=received_at, building_code=site.code,
                    unit_number=unit["unit_number"] if unit else None,
                    unit_type=unit["type"] if unit else None,
                    category=category, urgency=urgency, arrival_window=window,
                    contract_number=site.contract["contract_number"],
                    tier=site.contract["tier"], canton=site.canton, region=site.region,
                ))

    arrivals.sort(key=lambda a: (a.received_at, a.building_code))
    return arrivals
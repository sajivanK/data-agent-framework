"""Business-hours calendars generated from deployment config and the `holidays` package.

One calendar per subdivision (for Switzerland: canton), plus `24x7`.
Calendars are generated, not read from a source, because the help desk computes
business hours in code. The `holidays` version is recorded on every calendar so
a mismatch with the help desk's own version is visible.

Holiday names come in a fixed language (calendars.language in the deployment).
Without it, `holidays` names them in the language of the machine's locale, so the
same load would give different names on a laptop and in the tools container.
Dates never depend on the language.

Contract calendars (a canton's holidays plus the contract's own overrides) are
built in dbt (models/canonical/calendars.sql), because the overrides are source
data that arrive with the snapshot.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date

import holidays


@dataclass(frozen=True)
class Calendar:
    calendar_id: str
    name: str
    timezone: str
    country: str | None
    subdivision: str | None
    business_hours: dict[str, list[list[str]]]
    holidays: tuple[tuple[date, str], ...]
    generated_by: str


ALWAYS_OPEN = {d: [["00:00", "24:00"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}


def calendar_id_for(prefix: str, subdivision: str) -> str:
    return f"{prefix}{subdivision.lower()}"


def build_calendars(cal_cfg: dict, subdivisions: set[str]) -> list[Calendar]:
    country = cal_cfg["country"]
    years = list(cal_cfg["years"])
    language = cal_cfg.get("language")
    probe = holidays.country_holidays(country)
    if not language:
        raise ValueError("calendars.language is required (e.g. de): without it holiday names "
                         "follow the machine's locale")
    if language not in probe.supported_languages:
        raise ValueError(f"calendars.language {language!r} not supported for {country} by holidays "
                         f"{holidays.__version__}: {sorted(probe.supported_languages)}")
    supported = set(probe.subdivisions)
    unknown = sorted(s for s in subdivisions if s not in supported)
    if unknown:
        raise ValueError(f"Subdivisions not known to holidays {holidays.__version__} for {country}: {unknown}")

    version = f"holidays {holidays.__version__}"
    result = []
    for sub in sorted(subdivisions):
        hol = holidays.country_holidays(country, subdiv=sub, years=years, language=language)
        result.append(Calendar(
            calendar_id=calendar_id_for(cal_cfg["id_prefix"], sub),
            name=f"{country}-{sub} business hours",
            timezone=cal_cfg["timezone"],
            country=country,
            subdivision=sub,
            business_hours=cal_cfg["business_hours"],
            holidays=tuple(sorted(hol.items())),
            generated_by=version,
        ))
    result.append(Calendar(
        calendar_id="24x7", name="Around the clock", timezone=cal_cfg["timezone"],
        country=None, subdivision=None, business_hours=ALWAYS_OPEN, holidays=(),
        generated_by="static",
    ))
    return result


def calendar_rows(calendars: list[Calendar]) -> tuple[list[tuple], list[tuple]]:
    cal_rows = [(c.calendar_id, c.name, c.timezone, c.country, c.subdivision,
                 json.dumps(c.business_hours), c.generated_by) for c in calendars]
    hol_rows = [(c.calendar_id, d, n) for c in calendars for d, n in c.holidays]
    return cal_rows, hol_rows

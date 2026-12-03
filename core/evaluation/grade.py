"""Grade one model answer against the golden oracle and the tool results.

Deterministic, no model as judge. Checks per case:

  tool       the model called a tool that answered with the expected metric
  value      the oracle's value(s) appear in the answer (ratios as percent; grouped
             answers need 80% of the group values)
  based_on   the count the number rests on appears (ungrouped answers)
  receipt    on synthetic data, the answer says so
  grounded   every number in the answer appears in a tool result, or sits in a
             sentence labelled "derived" (dates, times, codes and small integers are
             not counted as numbers)
  refusal    for questions the tools cannot answer: the answer says so and invents
             no number

A check that does not apply to a case is None.
"""

from __future__ import annotations

import re
from decimal import Decimal

MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
STRIP = [
    r"\b\d{4}-\d{2}-\d{2}(?:[t ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:z|[+-]\d{2}:?\d{2})?)?",  # ISO dates
    r"\b\d{1,2}:\d{2}(?::\d{2})?\b",                                  # times
    rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+{MONTHS}(?:,?\s+\d{{4}})?",     # 3 September 2026
    rf"\b{MONTHS}\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?:,?\s+\d{{4}})?",   # September 3, 2026
    r"\b[a-z]+[-_]?\d[\w-]*",                                          # codes: BTW4, P2, Q3, AFS-2026-002
    r"\b\d+[-/]\d+\b",                                                 # unit numbers, ranges like 3-05
    r"\b(?:19|20)\d{2}\b",                                             # years
]
NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:[,'’]\d{3})+|\d+)(\.\d+)?")
# "says it cannot answer": no <up to 4 words> metric/score/data, not <...> available,
# can't/cannot <verb>, no client/grouping, only as a snapshot. Widened after GPT wrote
# "There's no governed customer satisfaction score available".
REFUSAL = re.compile(
    r"\bno\s+(?:[\w-]+\s+){0,4}(?:metric|score|measure|data|figure|number|record|field|grouping|"
    r"dimension|breakdown|client)s?\b|"
    r"\b(?:not|isn't|is not|aren't|are not)\s+(?:[\w-]+\s+){0,3}(?:available|tracked|recorded|"
    r"captured|covered|possible|supported|listed|found|known|present|included)\b|"
    r"\b(?:can't|cannot|can not|unable to|couldn't|could not|don't|do not|doesn't|does not)\s+"
    r"(?:give|answer|provide|track|have|measure|break|group|split|show|report|calculate|compute|"
    r"verify|find|see|locate|identify|match|confirm)\b|"
    r"\bnot a (?:known )?client\b|\bonly (?:as of|at|for) (?:the )?(?:data's )?(?:as-of|current|now)\b|"
    r"\bsnapshot\b", re.I)
SMALL = 12


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
WORD_NUMBER = re.compile(r"\b(" + "|".join(WORDS) + r")\b", re.I)


def answer_numbers(text: str) -> list[tuple[float, str, str]]:
    """(value, as written, its sentence) for every number left after dates, times and
    codes are removed. Small integers are kept here (a count of 2 is an answer)."""
    found = []
    for sentence in _sentences(text):
        # "Two requests missed" is the number 2 (found by the first GPT run).
        clean = WORD_NUMBER.sub(lambda m: str(WORDS[m.group(1).lower()]), sentence.lower())
        for pattern in STRIP:
            clean = re.sub(pattern, " ", clean)
        for m in NUMBER.finditer(clean):
            raw = m.group(0)
            value = float(re.sub(r"[,'’]", "", m.group(1)) + (m.group(2) or ""))
            found.append((value, raw, sentence))
    return found


def _numbers_in(obj, out: set[float]) -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float, Decimal)):
        v = float(obj)
        out.add(v)
        if 0 <= v <= 1:
            out.update({round(v * 100, 1), float(round(v * 100))})
        out.update({round(v, 2), round(v, 1), float(round(v))})
    elif isinstance(obj, str):
        for m in NUMBER.finditer(obj):
            v = float(re.sub(r"[,'’]", "", m.group(1)) + (m.group(2) or ""))
            out.update({v, round(v, 1), float(round(v))})
    elif isinstance(obj, dict):
        for v in obj.values():
            _numbers_in(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _numbers_in(v, out)


def _close(a: float, b: float, unit: str) -> bool:
    if unit == "usd":
        return abs(a - b) <= max(0.00006, abs(b) * 0.005)
    return abs(a - b) <= 0.051


def _expected(value, unit: str) -> list[float]:
    v = float(value)
    if unit == "ratio":
        return [round(v * 100, 1), float(round(v * 100))]
    if unit == "usd":
        return [v]
    return [float(round(v))]


def _present(value, unit: str, numbers: list[float]) -> bool:
    return any(_close(n, e, unit) for e in _expected(value, unit) for n in numbers)


def grade(case: dict, metric_id: str, unit: str | None, oracle_rows: list[tuple] | None, answer: str,
          tool_log: list[dict]) -> dict:
    call, expect = case["call"], case.get("expect") or {}
    numbers = answer_numbers(answer)
    values = [n for n, _, _ in numbers]
    tool_numbers: set[float] = set()
    for entry in tool_log:
        _numbers_in(entry.get("result"), tool_numbers)
    # Small integers are not checked for grounding: list positions, "two misses", months.
    ungrounded = [raw for n, raw, sentence in numbers
                  if not (n.is_integer() and n <= SMALL and "." not in raw)
                  and "derived" not in sentence.lower()
                  and not any(abs(n - t) <= 0.051 for t in tool_numbers)]
    checks: dict = {"tool": None, "value": None, "based_on": None, "receipt": None,
                    "grounded": not ungrounded, "refusal": None}

    if expect.get("error"):
        plain = answer.replace("\u2019", "'")  # models often write can\u2019t, isn\u2019t
        checks["refusal"] = bool(REFUSAL.search(plain)) and not ungrounded
        return {"checks": checks, "ungrounded": ungrounded, "passed": checks["refusal"]}

    want_tool = call.get("tool", "get_metric")
    checks["tool"] = _metric_id(want_tool, metric_id, tool_log) is not None

    if want_tool == "list_records":
        checks["value"] = _present(oracle_rows[0][0], "count", values) if oracle_rows else False
    elif oracle_rows:
        if call.get("group_by"):
            hits = sum(_present(r[-2], unit, values) for r in oracle_rows if r[-2] is not None)
            total = sum(1 for r in oracle_rows if r[-2] is not None)
            checks["value"] = total > 0 and hits / total >= 0.8
        else:
            value, based_on = oracle_rows[0][-2], oracle_rows[0][-1]
            checks["value"] = value is not None and _present(value, unit, values)
            checks["based_on"] = _present(based_on, "count", values)

    receipts = [e["result"].get("receipt") for e in tool_log
                if isinstance(e.get("result"), dict) and e["result"].get("receipt")]
    if any(r.get("synthetic") for r in receipts):
        checks["receipt"] = "synthetic" in answer.lower()

    passed = all(v for v in checks.values() if v is not None)
    return {"checks": checks, "ungrounded": ungrounded, "passed": passed}


def _metric_id(want_tool: str, metric_id: str, tool_log: list[dict]) -> str | None:
    """The expected metric, if the model got it from the expected tool without an error."""
    for e in tool_log:
        r = e.get("result")
        if e["name"] == want_tool and isinstance(r, dict) and "error" not in r \
                and (r.get("metric") or {}).get("id") == metric_id:
            return metric_id
    return None

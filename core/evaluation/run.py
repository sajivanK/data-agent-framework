"""Ask a real model the golden questions through the MCP tools, and grade the answers.

    .venv\\Scripts\\python.exe -m core.evaluation --deployment local-alpstein --model <openai model id>
    .venv\\Scripts\\python.exe -m core.evaluation --deployment local-alpstein --list-models
    .venv\\Scripts\\python.exe -m core.evaluation --deployment local-alpstein --scripted   (no key, tests the harness)

The model sees exactly what Claude Desktop sees: the server's instructions and its 7
tools, started over stdio as scripts/mcp_server.py (read-only, analytics_reader). It
runs on this machine; nothing is exposed to the internet. The OpenAI API receives the
questions, the tool descriptions and the tool results (governed metrics, codes and
states: no message text, no personal data).

The oracles run separately with the owner connection (core.db.connect), never through
the model. Each answer is graded by core/evaluation/grade.py; a JSON report with every
answer and tool call is written to deployments/<name>/eval-runs/ (git-ignored).

Needs OPENAI_API_KEY in .env or the environment (pip install -r requirements-eval.txt).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml
from mcp import Client, StdioServerParameters

from core.definitions import REPO_ROOT
from core.evaluation.grade import grade
from core.semantic.catalog import load_catalog
from core.semantic.engine import SemanticError, resolve_metric

MAX_TOOL_ROUNDS = 10
CHECKS = ("tool", "value", "based_on", "receipt", "grounded", "refusal")


def _payload(result) -> dict | str:
    data = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if isinstance(data, dict):
        return data.get("result", data) if set(data) == {"result"} else data
    text = result.content[0].text if result.content else ""
    try:
        return json.loads(text)
    except ValueError:
        return text


class OpenAIModel:
    """Tool loop on the OpenAI Responses API (tool calling needs it)."""

    def __init__(self, model: str, instructions: str, tools: list, reasoning: str | None):
        from openai import OpenAI

        self.client, self.model, self.instructions, self.reasoning = OpenAI(), model, instructions, reasoning
        self.tools = [{"type": "function", "name": t.name, "description": t.description or "",
                       "parameters": t.input_schema if hasattr(t, "input_schema") else t.inputSchema,
                       "strict": False} for t in tools]

    async def answer(self, question: str, call_tool) -> tuple[str, list, dict]:
        log, usage = [], {"input_tokens": 0, "output_tokens": 0}
        extra = {"reasoning": {"effort": self.reasoning}} if self.reasoning else {}
        response = await asyncio.to_thread(self.client.responses.create, model=self.model,
                                           instructions=self.instructions, tools=self.tools,
                                           input=question, **extra)
        for _ in range(MAX_TOOL_ROUNDS):
            self._add_usage(usage, response)
            calls = [item for item in response.output if item.type == "function_call"]
            if not calls:
                return response.output_text, log, usage
            outputs = []
            for c in calls:
                args = json.loads(c.arguments or "{}")
                result = await call_tool(c.name, args)
                log.append({"name": c.name, "args": args, "result": result})
                outputs.append({"type": "function_call_output", "call_id": c.call_id,
                                "output": result if isinstance(result, str) else json.dumps(result)})
            response = await asyncio.to_thread(self.client.responses.create, model=self.model,
                                               instructions=self.instructions, tools=self.tools,
                                               previous_response_id=response.id, input=outputs, **extra)
        self._add_usage(usage, response)
        return response.output_text or "(stopped: too many tool rounds)", log, usage

    @staticmethod
    def _add_usage(usage: dict, response) -> None:
        u = getattr(response, "usage", None)
        if u:
            usage["input_tokens"] += u.input_tokens or 0
            usage["output_tokens"] += u.output_tokens or 0


class ScriptedModel:
    """Makes the golden tool call itself and writes a plain answer from the result.
    Tests the harness and the grader end to end without an API key; should pass all."""

    def __init__(self, cases: dict):
        self.cases = cases

    async def answer(self, question: str, call_tool) -> tuple[str, list, dict]:
        case = self.cases[question]
        args = {k: v for k, v in case["call"].items() if k != "tool"}
        name = case["call"].get("tool", "get_metric")
        result = await call_tool(name, args)
        log = [{"name": name, "args": args, "result": result}]
        if not isinstance(result, dict) or "error" in result:
            msg = result.get("message") if isinstance(result, dict) else result
            return f"I can't answer that from this data: {msg}", log, {}
        receipt = result.get("receipt", {}).get("summary") or ""
        if name == "list_records":
            return f"{result['count']} records match. {receipt}", log, {}
        lines = [f"{result['total'].get('value_display')} based on {result['total'].get('based_on')} records."]
        for row in result.get("rows") or []:
            lines.append(f"- {row.get('value_display')} based on {row.get('based_on')}")
        return "\n".join(lines + [receipt]), log, {}


def _oracle(conn, case: dict):
    if not case.get("oracle"):
        return None
    with conn.cursor() as cur:
        cur.execute(case["oracle"])
        rows = cur.fetchall()
    conn.rollback()
    return rows


async def evaluate(deployment: str, model_name: str | None, scripted: bool, only: list[str] | None,
                   reasoning: str | None) -> int:
    from core.db import connect

    catalog = load_catalog(deployment)
    cases = (yaml.safe_load((REPO_ROOT / "deployments" / deployment / "golden.yaml")
                            .read_text(encoding="utf-8")) or {}).get("cases") or []
    if only:
        cases = [c for c in cases if c["id"] in only]
    params = StdioServerParameters(command=sys.executable,
                                   args=[str(REPO_ROOT / "scripts" / "mcp_server.py"), "--deployment", deployment])
    results = []
    async with Client(params, read_timeout_seconds=120) as client:
        tools = (await client.list_tools()).tools
        instructions = client.instructions or ""

        async def call_tool(name, args):
            return _payload(await client.call_tool(name, args))

        model = (ScriptedModel({c["question"]: c for c in cases}) if scripted
                 else OpenAIModel(model_name, instructions, tools, reasoning))
        label = "scripted" if scripted else model_name
        print(f"Evaluating {label} on {len(cases)} golden questions ({deployment})\n")
        with connect() as conn:
            for case in cases:
                started = time.monotonic()
                try:
                    metric = resolve_metric(catalog, case["call"]["metric"])
                    metric_id, unit = metric.id, metric.unit
                except SemanticError:
                    metric_id, unit = None, None
                try:
                    answer, log, usage = await model.answer(case["question"], call_tool)
                    error = None
                except Exception as e:  # noqa: BLE001 - one failed case must not stop the run
                    answer, log, usage, error = "", [], {}, f"{type(e).__name__}: {e}"
                graded = grade(case, metric_id, unit, _oracle(conn, case), answer, log)
                if error:
                    graded["passed"] = False
                marks = " ".join(f"{k}:{'-' if v is None else ('ok' if v else 'NO')}"
                                 for k, v in graded["checks"].items())
                print(f"{'PASS' if graded['passed'] else 'FAIL'} {case['id']:<34} {marks}")
                if error:
                    print(f"       {error}")
                if graded["ungrounded"]:
                    print(f"       numbers not found in any tool result: {', '.join(graded['ungrounded'])}")
                if not graded["passed"]:
                    calls = ", ".join(f"{e['name']}({json.dumps(e['args'], ensure_ascii=False)})" for e in log) or "none"
                    print(f"       tools: {calls}")
                    for line in (answer or "(no answer)").strip().splitlines():
                        print(f"       | {line}")
                results.append({"id": case["id"], "question": case["question"], "answer": answer,
                                "tool_calls": log, "usage": usage, "error": error,
                                "seconds": round(time.monotonic() - started, 1), **graded})

    passed = sum(r["passed"] for r in results)
    tokens_in = sum(r["usage"].get("input_tokens", 0) for r in results)
    tokens_out = sum(r["usage"].get("output_tokens", 0) for r in results)
    print(f"\n{passed} of {len(results)} answers pass")
    for check in CHECKS:
        applied = [r for r in results if r["checks"][check] is not None]
        if applied:
            print(f"  {check:<9} {sum(bool(r['checks'][check]) for r in applied)} of {len(applied)}")
    if tokens_in or tokens_out:
        print(f"  tokens: {tokens_in} in, {tokens_out} out")

    out_dir = REPO_ROOT / "deployments" / deployment / "eval-runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{datetime.now():%Y%m%d-%H%M%S}-{label.replace('/', '_')}.json"
    path.write_text(json.dumps({"model": label, "deployment": deployment, "passed": passed,
                                "total": len(results), "results": results},
                               indent=2, default=str, ensure_ascii=False), encoding="utf-8")
    print(f"  report: {path.relative_to(REPO_ROOT)}")
    return 0 if passed == len(results) else 1


def main(argv: list[str] | None = None) -> int:
    from core.env import load_env_file

    load_env_file()
    p = argparse.ArgumentParser(prog="python -m core.evaluation", description=__doc__.split("\n\n")[0])
    p.add_argument("--deployment", default=os.environ.get("DEPLOYMENT"))
    p.add_argument("--model", default=os.environ.get("OPENAI_MODEL"), help="OpenAI model id (or OPENAI_MODEL in .env)")
    p.add_argument("--reasoning", choices=["none", "minimal", "low", "medium", "high"],
                   help="reasoning effort, for reasoning models")
    p.add_argument("--case", action="append", help="run only this case id (repeatable)")
    p.add_argument("--scripted", action="store_true", help="no model: test the harness and grader")
    p.add_argument("--list-models", action="store_true", help="list the GPT models your key can use")
    args = p.parse_args(argv)
    if args.list_models or (not args.scripted and not args.model):
        if not os.environ.get("OPENAI_API_KEY"):
            print("Set OPENAI_API_KEY in .env first.", file=sys.stderr)
            return 2
        from openai import OpenAI

        names = sorted(m.id for m in OpenAI().models.list() if m.id.startswith("gpt"))
        print("GPT models your key can use:\n  " + "\n  ".join(names))
        if not args.list_models:
            print("\nPick one with --model (or OPENAI_MODEL in .env).")
        return 0 if args.list_models else 2
    if not args.deployment:
        print("Give --deployment or set DEPLOYMENT in .env", file=sys.stderr)
        return 2
    return asyncio.run(evaluate(args.deployment, args.model, args.scripted, args.case, args.reasoning))

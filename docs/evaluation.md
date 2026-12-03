# Real-model evaluation (M5.3)

A model answers the golden questions (`deployments/<name>/golden.yaml`) in plain
words, using only the MCP server's 7 tools, exactly as in Claude Desktop. Each
answer is graded against the golden oracle, without a model as judge.

## Setup (once)

```powershell
.venv\Scripts\pip install -r requirements-eval.txt
```

Add your OpenAI key to `.env` (never commit it):

```
OPENAI_API_KEY=sk-...
```

The analytics database must be running with data loaded and `dbt build` done.
The oracles use the owner password (`ANALYTICS_DB_PASSWORD`) from `.env`.

## Run

```powershell
# 1. Test the harness without a model (no key, no cost). Must pass all.
.venv\Scripts\python.exe -m core.evaluation --deployment local-alpstein --scripted

# 2. See which GPT models your key can use
.venv\Scripts\python.exe -m core.evaluation --deployment local-alpstein --list-models

# 3. Start small: two questions, then the full set
.venv\Scripts\python.exe -m core.evaluation --deployment local-alpstein --model <model id> --case volume_2026 --case error_unknown_metric
.venv\Scripts\python.exe -m core.evaluation --deployment local-alpstein --model <model id>
```

`--reasoning low|medium|high` sets the reasoning effort for reasoning models.

## What is checked

| check | passes when |
|---|---|
| tool | the model got the expected metric from the expected tool |
| value | the oracle's value is in the answer (ratios as percent; 80% of group values) |
| based_on | the count the number rests on is in the answer |
| receipt | on synthetic data, the answer says "synthetic" |
| grounded | every number is in a tool result, or in a sentence labelled "derived" |
| refusal | for unanswerable questions: says so and invents no number |

Dates, times, codes (BTW4, P2, AFS-2026-002) and integers up to 12 are not
checked for grounding.

## What leaves this machine

The OpenAI API receives the questions, the tool descriptions and the tool results:
governed metrics, codes and states. No message text and no personal data, the
same as Claude Desktop. The report with every answer and tool call is written to
`deployments/<name>/eval-runs/` (git-ignored).

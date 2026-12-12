# Harness tool-call budget: the "function invocation limit" failure

These budgets bound one long-running project session. They control model work
within that session; they do not change task ownership, progress persistence,
or the requirement to verify real project effects.

**Status:** fixed in code 2026-12-12. Requires a rebuild to take effect (see
[Deploying](#deploying)). Diagnosed from a live report:

> Reason stopped: The harness reached its function invocation limit; one deep-read step also timed out.

If you are seeing that message **now**, jump to [Runbook](#runbook).

## What this is

`agent-framework-core` (1.17.0) enforces **two independent budgets**, and they
are easy to confuse. Almost every wasted hour on this issue came from tuning the
wrong one.

| | Outer loop | Inner tool-call loop |
|---|---|---|
| Bounds | How many times the agent is **re-run** while todos remain | How many **model roundtrips** one run may make |
| Our setting | `MAX_RUN_ITERATIONS` (8), `GENERATOR_MAX_ITERATIONS` (12) | `HARNESS_MAX_FUNCTION_ITERATIONS` (40) |
| Library knob | `loop_max_iterations` | `function_invocation_configuration["max_iterations"]` |
| Enforced in | `agent_framework/_harness/_loop.py` | `agent_framework/_tools.py` |
| On exhaustion | Loop stops; todos may remain | One final no-tools call; if empty, a **fixed sentence becomes the answer** |

**Raising `MAX_RUN_ITERATIONS` does not help with an inner-budget stall.** It was
in fact raised from 3 to 8 for exactly this symptom, which only increased the
number of wasted iterations.

## Root cause

Three defects compounded. All three are addressed below.

**1. The inner budget was never configured.** Nothing in `/opt/core-services`
populated `function_invocation_configuration`, so the ceiling came from
`agent_framework/_tools.py:107` — `DEFAULT_MAX_ITERATIONS = 40` — a library
constant that can move on a version bump without any change on our side.

**2. Exhaustion produced a convincing fake answer.** Exhausting the budget does
not raise. The library asks for one final response with tools disabled, and if
that comes back empty it substitutes a fixed sentence
(`_tools.py:109`, injected at `_tools.py:2023-2043`):

```
Function invocation limit reached before a final answer could be produced.
```

It arrives with **`finish_reason == "stop"`** and non-empty text, so it
satisfied every completion test the service had. A run that did no work could be
reported as `completed` with that apology as its entire output.

**3. The fallback poisoned the loop's context.** The loop's default feedback
recorder captures the response text (`_loop.py:304`) and injects the progress log
as the next iteration's input (`_loop.py:309`, rendered at `_loop.py:803`), so
each remaining iteration restarted from:

```
Progress so far:
- Function invocation limit reached before a final answer could be produced.
```

Observed in `data/sessions/55c7bd1e-480d-4e93-8626-2131ef0aa538.json`: 6 fallback
occurrences, 5 replayed as progress context, 79 tool-call groups, no verifiable
progress. Also present in `0b1d0b90-6f3c-41cb-a68c-12087eade694.json` (4).

**The deep-read timeout is the same wound.** The primary MCP tool allows
`request_timeout=300` (app.py), and the library retries up to
`DEFAULT_MAX_CONSECUTIVE_ERRORS_PER_REQUEST = 3` (`_tools.py:106`). Each retry
spends roundtrips from the same 40, so one slow read can absorb a large share of
the budget before real work starts — which is why both failures were reported
together.

### Correction to the first diagnosis

An earlier version of this document claimed the condition produced **no log
line**. That was wrong, and the error is worth recording: the first check used
`docker logs --tail 400`, which only covered recent health polls. The library
*does* log it at INFO on the `agent_framework` logger:

```
Maximum iterations reached (40). Requesting final response without tools.
```

A full-history search found **12 occurrences on 2026-12-12 alone**, including a
cluster of 5 between 16:44 and 16:57 — all reporting `(40)`, confirming the
library default was the ceiling in force. The real problem was never total
silence; it was that the line sits among ~25k `httpx` lines, says nothing about
our configuration, and never reached the trace stream or the user-facing report.
**Search the full log, not the tail, before concluding something is unlogged.**

## The fix

**Behavior-neutral by default.** `HARNESS_MAX_FUNCTION_ITERATIONS` defaults to
the same 40 the library would have used. The point is to make the ceiling
explicit, tunable, and *reportable* — not to silently change throughput.

1. **Explicit budget**, defined in [pipeline.py](../agent-framework-service/pipeline.py)
   and applied by `apply_function_invocation_budget` at the single
   client-construction chokepoint `build_client` in [app.py](../agent-framework-service/app.py),
   so the harness, all three pipeline stages, and the task runner share one
   configured ceiling. Optional `HARNESS_MAX_FUNCTION_CALLS` caps total tool
   executions for cost control.
2. **Classified, not echoed.** `is_invocation_limit_text` matches the library's
   own constant (imported, with a literal fallback so a rename cannot break
   startup). `run_outcome` now reports `finish_reason="invocation_limit"`,
   refuses to mark such a run `completed`, emits an `invocation_limit` trace
   event plus a `WARNING`, and **drops the apology sentence** instead of printing
   it as the agent's note.
3. **Loop stops instead of replaying.** `stop_on_invocation_limit` wraps the
   `should_continue` predicate in both the harness and the pipeline stages. The
   loop breaks before building the next iteration's input, which is precisely
   what prevents the "Progress so far" poisoning.
4. **Generator stage flags it.** The live path is the three-stage pipeline, so
   the generator replaces the apology with a `[HARNESS NOTICE: ...]` marker,
   following the existing `finish_reason == "length"` precedent, while keeping
   any real tool output collected before the stall.
5. **Budget shown in the report.** `_build_status_report` now prints
   `tool-call budget: N roundtrips per iteration` alongside the loop budget.

### Tests

Added to [test_app.py](../agent-framework-service/test_app.py) and
[test_redesign.py](../agent-framework-service/test_redesign.py):

- the fallback is not a completed run, and its text never reaches the response
- `is_invocation_limit_text` matches the sentence (and whitespace variants) only
- the loop stops on exhaustion and delegates otherwise
- `build_client` actually pins the budget
- `run_pipeline` emits the generator notice and does not report `completed`

Run them (no running service required):

```bash
cd /opt/core-services/agent-framework-service
docker run --rm --network none -v "$PWD":/src -w /src \
  -e OPENAI_MODEL=test-model -e OPENAI_API_KEY=test-key -e MCP_BRIDGE_API_KEY=test \
  agent-framework-service:latest \
  python -m unittest test_app test_redesign test_task_runner
```

Known unrelated failures in that suite: five `test_app` errors from stale
`chat()` call sites (the route takes `(req, request)`; the tests pass one
argument), and `test_platform_tasks` subject-isolation asserting 404 but getting
503 when run with `--network none`.

## Deploying

The service image **bakes the code in** — only `/run/mcp-bridge` and the gateway
token are mounted — so editing host files changes nothing until a rebuild:

```bash
cd /opt/core-services/agent-framework-service
docker-compose build && docker-compose up -d
docker-compose logs -f   # expect no "Maximum iterations reached" during a healthy run
```

Confirm the budget is live:

```bash
docker exec agent-framework sh -lc 'env | grep HARNESS_MAX_FUNCTION'   # only if overridden
docker logs agent-framework 2>&1 | grep -c "Maximum iterations reached"
```

## Runbook

When a run reports `invocation_limit` (or you see the apology sentence):

**1. Confirm it is the inner budget.**

```bash
docker logs agent-framework 2>&1 | grep "Maximum iterations reached" | tail -5
docker logs agent-framework 2>&1 | grep '"event": "invocation_limit"' | tail -5
```

The number in `Maximum iterations reached (N)` is the ceiling actually in force.
If it is not your configured `HARNESS_MAX_FUNCTION_ITERATIONS`, the container is
running a stale image — rebuild.

**2. Decide which of the two real causes applies.**

*The task genuinely needs more roundtrips* (large investigation, many files).
Raise the budget in `docker-compose.yml`, rebuild, restart:

```yaml
HARNESS_MAX_FUNCTION_ITERATIONS: "60"
```

Mind the interaction with wall clock: roundtrips are bounded by
`MAX_RUN_SECONDS` (1800s) and `GENERATOR_CONFIG.max_seconds` (1800s) too. Budget
with **prefill**, not decode — see [Runner throughput](#runner-throughput). At
the measured ~8.2s average prefill per request, 40 roundtrips is roughly 5.5
minutes of model time, so 1800s leaves genuine room: raising this to 60-80 is
reasonable when a task really needs the depth.

*Roundtrips are being wasted on retries* (the more common case). Look for a slow
or failing tool before the stall:

```bash
docker logs agent-framework 2>&1 | grep -E '"event": "(tool_|stage_error|invocation_limit)' | tail -20
```

A tool stalling at the 300s `request_timeout` and retrying 3 times burns ~15
minutes and a chunk of the budget. Fix the slow read or narrow the request
instead of raising the budget; splitting one broad "read everything" step into
targeted steps is usually the real fix.

**3. If tool executions (not roundtrips) are the cost concern**, cap them
directly — this is best-effort and checked *after* each parallel batch:

```yaml
HARNESS_MAX_FUNCTION_CALLS: "120"
```

## Runner throughput

Budget decisions in this service used to cite "~11 tok/s local decode speed."
**That figure was wrong by roughly 5x** and has been corrected in
[app.py](../agent-framework-service/app.py) and
[pipeline.py](../agent-framework-service/pipeline.py). It had been
copied between comments without ever being measured — including into the first
version of this document.

Measured from the Basalt runner's own estimator, which serves a web UI and a
JSON `/metrics` endpoint on port **8055** (1604 requests, 2026-12-12):

```bash
curl -s http://127.0.0.1:8055/metrics | python3 -m json.tool | head -40
```

| Metric | Measured |
|---|---|
| Decode, lifetime | **51.6 tok/s** |
| Decode, median per request | 52.3 tok/s |
| Decode, best (least contended) | **81.7 tok/s** |
| Prefill | ~1771 tok/s (best 1859) |
| Prefill share of model wall-clock | **76.4%** |
| Prefill cost per request | ~8.2s avg |
| Avg prompt size | 14,494 tokens |
| Prompt cache reuse | **1.30%** |
| Slots | **1** (observed queue waits of 44s) |

**Decode was never the constraint.** Three things actually govern latency:

1. **Prefill dominates** — 76.4% of model wall-clock. With ~14.5k prompt tokens
   per request and almost no cache reuse, every roundtrip re-reads a large
   prompt. A 177k-token prefill was observed taking 103s.
2. **There is one slot.** `slots.total: 1`, so concurrent harness requests
   serialize. Queue waits of 44s were observed with depth 2. Parallel stages or
   overlapping chats do not get parallel inference.
3. **Context size is the lever**, not output size. Trimming prompt/context pays
   off roughly 34x more than trimming `max_output_tokens`, given the
   1771 tok/s prefill vs 52 tok/s decode ratio.

Two caveats on these numbers:

- They were captured while the runner was **actively serving a chat**, so the
  decode figures are **floors, not ceilings**. The 81.7 tok/s best-case sample
  is the closest thing here to an uncontended reading.
- The request log is dominated by short probe traffic: 1355 of 1604 completions
  are `tg=16` ending at `end=length`, which is capability probing rather than
  harness work. Per-request averages are skewed by it; prefer the lifetime
  totals and the best-case samples above.

Separately worth noting while reading those logs: 1272 `max tokens reached while
thinking, no answer` warnings. Reasoning-budget exhaustion on this model is its
own distinct failure mode (`thinking budget 24576, output cap 32768`) and is not
the same thing as the tool-call budget this document covers.

## Watch items

- `INVOCATION_LIMIT_FALLBACK_TEXT` imports a **private** library symbol
  (`agent_framework._tools._FUNCTION_INVOCATION_LIMIT_FALLBACK_TEXT`) with a
  literal fallback. On an `agent-framework-core` upgrade, confirm the constant
  still exists and the sentence is unchanged; if it is renamed, detection
  degrades to the stale literal and an exhausted run would again read as a
  normal finish.
- `DEFAULT_MAX_ITERATIONS` (40) is only a *default* we now mirror. If a future
  version changes it, our explicit setting keeps behavior stable — that is the
  point — but the comments quoting "40 in 1.17.0" should be refreshed.
- The 300s MCP `request_timeout` is still generous relative to the budget. It was
  left alone deliberately (some legitimate reads are slow), but if retry storms
  recur, a shorter timeout for read-type tools is the next lever.

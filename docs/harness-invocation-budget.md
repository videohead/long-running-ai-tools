# Harness function-invocation budget: unconfigured, unlogged, and self-poisoning

**Status:** open, needs follow-up. Diagnosed 2026-12-12 from a live report; no
code or service changes made (the harness was in use at the time).

**Symptom reported by the caller:**

> Reason stopped: The harness reached its function invocation limit; one deep-read step also timed out.

**Severity:** medium-high. Runs burn their full wall-clock budget (up to 30 min)
and return a status stub instead of the requested work. There is no log line or
trace event for the triggering condition, so this fails silently from an
operator's point of view.

## Summary

Three separate defects compound here:

1. We configure the *outer* harness loop budget but never the *inner* per-run
   function-invocation budget, so the inner budget sits at the library default
   of 40 model roundtrips.
2. When that inner budget is exhausted, Agent Framework does not raise — it
   substitutes a fixed fallback sentence as the assistant's answer.
3. The harness loop then records that fallback sentence as its progress entry
   and injects it as the next iteration's context, so every remaining outer
   iteration restarts with no carried-forward progress.

None of the three emits a log line or trace event.

## Evidence

### 1. Two budgets, only one configured

The service sets `loop_max_iterations` in both the chat harness and the
pipeline generator stage:

- [app.py](core-services/agent-framework-service/app.py#L782) —
  `loop_max_iterations=MAX_RUN_ITERATIONS` (`MAX_RUN_ITERATIONS` default `8`,
  [app.py](core-services/agent-framework-service/app.py#L168))
- [pipeline.py](core-services/agent-framework-service/pipeline.py#L500) —
  `loop_max_iterations=config.max_iterations` (`GENERATOR_MAX_ITERATIONS`
  default `12`, [pipeline.py](core-services/agent-framework-service/pipeline.py#L177))

Inside the library, that value reaches only the harness loop, which caps the
number of *agent runs*:

```
agent_framework/_harness/_agent.py:348   loop_max_iterations: int | None = DEFAULT_MAX_ITERATIONS
agent_framework/_harness/_agent.py:666       max_iterations=loop_max_iterations   # -> _harness/_loop.py
agent_framework/_harness/_loop.py:756        if self.max_iterations is not None and work_iterations >= self.max_iterations
```

The function-invocation budget is a *different* knob, read from the chat
client's `function_invocation_configuration` and defaulting to 40:

```
agent_framework/_tools.py:107            DEFAULT_MAX_ITERATIONS: Final[int] = 40
agent_framework/_tools.py:1346           - ``max_iterations``: Limits the number of **LLM roundtrips** (iterations).
agent_framework/_tools.py:1370           ``max_iterations`` caps the number of model round-trips regardless of how ...
agent_framework/_tools.py:3263           max_iterations = self.function_invocation_configuration.get("max_iterations", DEFAULT_MAX_ITERATIONS)
```

A repo-wide search confirms we never set it:

```bash
rg -n -g '*.py' "function_invocation_configuration|max_function_calls" /opt/core-services
# (no matches)
```

So the effective per-run ceiling is 40 roundtrips, chosen by the library, not
by us — and it is invisible in our config surface.

### 2. Exhaustion is silent and produces a fake answer

When the budget runs out the library injects fixed text instead of raising:

```
agent_framework/_tools.py:109    _FUNCTION_INVOCATION_LIMIT_FALLBACK_TEXT: Final[str] = (
                                     "Function invocation limit reached before a final answer could be produced."
                                 )
agent_framework/_tools.py:2030   fallback_content = Content.from_text(_FUNCTION_INVOCATION_LIMIT_FALLBACK_TEXT)
agent_framework/_tools.py:2043   contents=[Content.from_text(_FUNCTION_INVOCATION_LIMIT_FALLBACK_TEXT)]
```

That sentence then flows through
[`run_outcome`](core-services/agent-framework-service/app.py#L1329) as if it
were a real assistant answer. Because it is non-empty and todos remain,
`stop_reason` becomes "stopped with N of M tracked tasks unfinished" and the
sentence is printed under "Last agent note" by
[`_build_status_report`](core-services/agent-framework-service/app.py#L1295).
The caller's quoted message is this path.

Container logs confirm the silence — filtering 32k log lines for the condition
returns nothing:

```bash
docker logs --tail 400 agent-framework 2>&1 \
  | grep -iE "timeout|timed out|iteration|limit|error|exceed|finish_reason|incomplete"
# (no output)
```

### 3. The fallback text poisons the loop's progress log

The loop's default `record_feedback` records the iteration's response text, and
that log is injected into the next iteration as a user message:

```
agent_framework/_harness/_loop.py:304    ... the iteration's response text (``last_result.text``) is recorded instead.
agent_framework/_harness/_loop.py:309    the next iteration's input as a single ``user`` message ("Progress so far: ...")
agent_framework/_harness/_loop.py:803    return Message(role="user", contents=[f"Progress so far:\n{body}"])
```

Since the response text *is* the fallback sentence, the next iteration receives:

```
Progress so far:
- Function invocation limit reached before a final answer could be produced.
```

Observed in stored sessions under
`/opt/core-services/agent-framework-service/data/sessions/`:

| Session | Fallback occurrences | Injected as "Progress so far" | Tool-call groups |
|---|---|---|---|
| `55c7bd1e-480d-4e93-8626-2131ef0aa538` | 6 | 5 | 79 groups, max index 96 |
| `0b1d0b90-6f3c-41cb-a68c-12087eade694` | 4 | — | — |

The 55c7bd1e session shows the loop re-entering five times with the fallback
sentence as its only carried context, accumulating 79 tool-call groups while
making no verifiable progress. Both sessions are pre-existing (2026-11-30 and
2026-12-01), so this is reproducible rather than a one-off.

### 4. The deep-read timeout feeds the same budget

The primary MCP tool allows a 300s per-request timeout:

- [app.py](core-services/agent-framework-service/app.py#L873) —
  `request_timeout=300` (agent-framework-mcp)
- [app.py](core-services/agent-framework-service/app.py#L886) —
  `request_timeout=120` (browser-mcp)

A read that exceeds 300s surfaces as a tool exception, and the library retries
up to its consecutive-error ceiling:

```
agent_framework/_tools.py:106    DEFAULT_MAX_CONSECUTIVE_ERRORS_PER_REQUEST: Final[int] = 3
```

Each retry consumes roundtrips from the same 40-roundtrip budget, and the
generator's `max_seconds=1800`
([pipeline.py](core-services/agent-framework-service/pipeline.py#L178)) leaves
room for several 300s stalls. So one slow deep read can plausibly consume a
large share of the budget before the real work starts — which matches the
caller's report of both failures appearing together.

## Why this was not caught

`MAX_RUN_ITERATIONS` carries a comment explaining it was raised from 3 to 8
precisely because runs were "stopping with pending todos and returning a
partial status stub." That change tuned the outer loop, but the inner
40-roundtrip ceiling was never the knob being adjusted, so raising the outer
budget increased the number of poisoned iterations rather than fixing the stall.
`test_app.py` asserts the outer call count
([test_app.py](core-services/agent-framework-service/test_app.py#L219)) and has
no coverage for inner-budget exhaustion.

## Follow-up actions

Ordered by value. None of these have been applied.

1. **Make the inner budget explicit and observable.** Set
   `function_invocation_configuration["max_iterations"]` (and consider
   `max_function_calls`) from a named env var alongside `MAX_RUN_ITERATIONS`, so
   the ceiling is a host policy decision rather than a library default. Include
   it in the `loop budget:` line of `_build_status_report`.
2. **Detect the fallback sentence and classify it.** `run_outcome` should treat
   `_FUNCTION_INVOCATION_LIMIT_FALLBACK_TEXT` as a distinct non-answer, set a
   dedicated `stop_reason` and `finish_reason` (e.g. `invocation_limit`), and
   emit a `trace_event` so the condition is greppable in logs. Match on the
   library constant, not a hand-copied string.
3. **Stop the progress-log poisoning.** Supply an explicit `record_feedback`
   that returns a terse summary (the library docs recommend this for production
   loops) and skips recording when the run produced only the fallback text. If
   the fallback is detected, the loop should break rather than spend remaining
   iterations.
4. **Bound deep reads below the budget.** Reconsider the 300s MCP
   `request_timeout` relative to the roundtrip budget, or give read-type tools a
   shorter timeout so a single stall cannot absorb a large share of the run.
5. **Add regression coverage** for inner-budget exhaustion: assert the stop
   reason, the trace event, and that the fallback text never reaches the
   progress log.

## Verification commands (read-only)

```bash
# Confirm the inner budget is still unconfigured
rg -n -g '*.py' "function_invocation_configuration|max_function_calls" /opt/core-services

# Library defaults in the running container
docker exec agent-framework sh -lc \
  'grep -n "DEFAULT_MAX_ITERATIONS\|invocation limit" /usr/local/lib/python3.12/site-packages/agent_framework/_tools.py'

# Affected sessions
grep -lc "Function invocation limit reached" \
  /opt/core-services/agent-framework-service/data/sessions/*.json
```

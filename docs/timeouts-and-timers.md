# Timeouts and timers across the platform

Every timeout, poll interval, TTL, and budget that governs one delegated run
or platform task, where it is defined, and which layer fires first. This is a
repeated problem area: when a run "times out", the message usually comes from
whichever layer has the *smallest* budget, not the one you were thinking of.
Start with [the firing-order table](#firing-order-who-times-out-first).

All values below were read from the code on 2026-12-12. Env overrides are
listed where they exist.

## The layered budget model

A delegated run is bounded by several independent layers. Each layer only
knows its own clock:

```mermaid
graph TD
    A[chatbot delegate<br/>HARNESS_RUN_BUDGET_MS 1830s] --> B[harness /chat<br/>MAX_RUN_SECONDS 1800s]
    B --> C[platform task<br/>TASK_MAX_STEP_SECONDS 600s per step]
    C --> D[generator stage<br/>GENERATOR max_seconds 1800s]
    D --> E[MCP tool calls<br/>request_timeout 300s / 120s]
    E --> F[ubuntu-mcp execute_command<br/>max_command_timeout 15-60s]
```

The chatbot ceiling must stay above the harness ceiling; the harness ceiling
must stay above any per-step ceiling; and so on. Raising an inner budget
without raising the outer one just moves where the timeout surfaces.

## Firing order: who times out first

| Layer | Budget (default) | Fires as |
|---|---|---|
| ubuntu-mcp `execute_command` | 15s (restricted policy) / 60s (full policy) | tool error returned to the model |
| browser-mcp navigation/click | 45s (`BROWSER_NAV_TIMEOUT_MS`) | tool error |
| MCP request roundtrip (harness side) | 300s primary mesh, 120s browser peer | `ToolException` / MCP timeout |
| Task-runner per-step | 600s (`TASK_MAX_STEP_SECONDS`) | `step_timeout` trace, step marked failed |
| Generator stage ceiling | 1800s (`GENERATOR_CONFIG.max_seconds`) | stage timeout (usually pre-empted by the step timeout above) |
| Planner stage | 120s | stage timeout |
| Evaluator stage | 300s | stage timeout |
| Harness `/chat` run | 1800s (`MAX_RUN_SECONDS`) | `run_timeout`, `finish_reason: "timeout"` |
| Chatbot dispatcher | 1830s + 30s (`HARNESS_RUN_BUDGET_MS`) | `HeadersTimeoutError` / abort — should never fire if the layers below are respected |

For platform tasks the 600s step timeout almost always fires before the
generator's 1800s stage ceiling; see
[pipeline-stages.md](pipeline-stages.md#generator).

## Agent Framework service (`agent-framework-service/`)

Defined in `app.py` unless noted. All are env-overridable.

| Constant | Default | Env override | Purpose |
|---|---|---|---|
| `MAX_RUN_SECONDS` | 1800 | `MAX_RUN_SECONDS` | Hard ceiling for one `/chat` pipeline run; on expiry the run stops with `finish_reason: "timeout"` |
| `RUN_ALERT_THRESHOLD_SECONDS` | = `MAX_RUN_SECONDS` | `RUN_ALERT_THRESHOLD_SECONDS` | When a long-run alert fires |
| `TASK_MAX_STEP_SECONDS` | 600 | `TASK_MAX_STEP_SECONDS` | Per-plan-step `asyncio.timeout` in the task runner |
| `TASK_MAX_TOTAL_SECONDS` | 604800 (7 days) | `TASK_MAX_TOTAL_SECONDS` | Total task deadline (`_deadline` in `task_runner.py`); exceeding it fails the task with `finish_reason: "timeout"` |
| `DEPENDENCY_TIMEOUT_SECONDS` | 5 | `DEPENDENCY_TIMEOUT_SECONDS` | Per-probe HTTP timeout for the dependency checker (litellm, MCP, session store, memory) |
| `DEPENDENCY_CHECK_INTERVAL_SECONDS` | 30 | `DEPENDENCY_CHECK_INTERVAL_SECONDS` | Dependency re-check cadence |
| `_MODEL_CACHE_TTL` | 60 | — (code constant) | Cache TTL for `resolve_model()` results |
| Model discovery HTTP | 5 | — | `httpx.AsyncClient(timeout=5)` in `resolve_model` |
| MCP primary mesh | `request_timeout=300` | — | `MCPStreamableHTTPTool` for agent-framework-mcp |
| MCP browser peer | `request_timeout=120` | — | `MCPStreamableHTTPTool` for browser-mcp |
| `TASK_MEMORY_TTL_DAYS` | 14 | `TASK_MEMORY_TTL_DAYS` | Expiry for task memory records (`expires_at`) |
| `TASK_MEMORY_MAX_AGE_DAYS` | 30 | `TASK_MEMORY_MAX_AGE_DAYS` | Max age for memory retrieval eligibility |

Stage budgets live in `pipeline.py` (`PLANNER_CONFIG` / `GENERATOR_CONFIG` /
`EVALUATOR_CONFIG`): planner 120s, generator 1800s, evaluator 300s; each
stage is wrapped in `asyncio.timeout(stage.max_seconds)` inside `run_pipeline`.
Generator iterations/output are `GENERATOR_MAX_ITERATIONS` (12) and
`GENERATOR_MAX_OUTPUT_TOKENS` (4096) — see
[pipeline-stages.md](pipeline-stages.md#tuning-knobs).

Note: the dependency checker's 5s probe timeout is shorter than a full
LiteLLM `/health` sweep (~19s with 187 endpoints registered). That is
expected — the checker probes liveliness endpoints, not the full health
sweep — but it means a slow `/health` call from other consumers will not be
covered by this checker.

## Chatbot (`chatbot/lib/ai/tools/delegate-agent-framework.ts`)

| Constant | Default | Env override | Purpose |
|---|---|---|---|
| `HARNESS_RUN_BUDGET_MS` | 1,830,000 (1830s) | — (code constant) | Undici `headersTimeout`/`bodyTimeout` ceiling for the held-open `POST /chat`; must stay above `MAX_RUN_SECONDS * 1000` |
| `PROGRESS_POLL_INTERVAL_MS` | 6000 | — | Poll cadence for `/runs/{session_id}/progress` while `/chat` is in flight |
| `TASK_POLL_INTERVAL_MS` | 5000 | `CHATBOT_PLATFORM_POLL_INTERVAL_MS` | Poll cadence for platform-task status |
| `TASK_MAX_WAIT_MS` | 86,400,000 (24h) | — (code constant) | Hard stop for the platform-task poll loop; on expiry the task is reported as still running |
| `BUSY_SESSION_WATCH_TIMEOUT_MS` | 1,800,000 (1800s) | `CHATBOT_BUSY_SESSION_WATCH_TIMEOUT_MS` | Ceiling for watching a 409 "busy" session; matches `MAX_RUN_SECONDS` |
| Poll retry policy | 3 retries, 200-2000ms backoff, factor 2 | — | Undici retry interceptor for idempotent GET polls (502/503/504 + connection errors) |
| Misc `AbortSignal.timeout` | 4s / 5s / 10s / 180s | — | Short per-call aborts (progress ping, cancel ack, etc.) and 180s ceilings on direct harness calls |

## MCP mesh

| Service | Constant | Default | Env override | Purpose |
|---|---|---|---|---|
| ubuntu-mcp | `max_command_timeout` (restricted policy) | 15 | — | Cap for `execute_command` under the restricted security policy |
| ubuntu-mcp | `max_command_timeout` (full policy) | 60 | — | Cap under the full policy |
| browser-mcp | `NAV_TIMEOUT_MS` | 45000 | `BROWSER_NAV_TIMEOUT_MS` | Playwright timeout for navigate/click/type actions |

## LiteLLM proxy (`core-services/litellm/`)

| Setting | Value | Purpose |
|---|---|---|
| `proxy_config_reload_interval_seconds` | 3600 | Config re-read cadence |
| Container healthcheck | interval 30s, timeout 10s, 3 retries, start_period 30s | Liveliness via `/health/liveliness` |
| DB healthcheck | interval 1s, timeout 5s | `pg_isready` |

There is no router-level `health_check_interval` or request timeout configured;
`/health` is on-demand only (each call probes every registered endpoint, so
its latency scales with model count — ~19s at 187 models).

## Docker healthchecks (compose files)

| Service | Interval | Timeout | Retries | Start period |
|---|---|---|---|---|
| agent-framework | 30s | 10s | 3 | 20s |
| agent-framework-mcp | 30s | 10s | 3 | 10s |
| session-store / memory | 30s | 5s | 3 | 10s |
| litellm | 30s | 10s | 3 | 30s |
| litellm-db | 1s | 5s | — | — |
| chatbot-web | 10s | 5s | 18 | — |
| hatchet | — | 3s | — | — |

## Runbook: a run timed out — which layer?

1. Read the error/finish message. `"Pipeline timed out after Ns"` → harness
   `MAX_RUN_SECONDS`. `"Step timed out after Ns"` → `TASK_MAX_STEP_SECONDS`.
   `"Task polling timed out after N hours"` → chatbot `TASK_MAX_WAIT_MS`.
   `HeadersTimeoutError` → chatbot dispatcher budget fell below the harness
   budget.
2. Check the trace events for the run_id (`run_timeout`, `step_timeout`,
   `stage_finish` durations) in the agent-framework logs — see
   [tool-chain-logging.md](tool-chain-logging.md).
3. Compare against the firing-order table above: the smallest enclosing
   budget fired. Fix that layer's knob, and only raise outer layers if the
   work genuinely needs more total time.
4. After changing any env-based value, rebuild/restart the affected service;
   the harness image bakes its code and reads env at container start.

## Failure mode: "No user query found in messages." (400 from the model)

Observed 2026-12-12 on `local/spark-qwen4-35b-a3b-basalt` during long
tool-heavy durable runs: a step failed at step 1 with

```
LiteLLM: model group 'local/spark-qwen4-35b-a3b-basalt' failed: Error code: 400
- OpenAIException - No user query found in messages.
```

**Root cause.** The basalt runner's embedded chat template raises this error
when a conversation contains no genuine user turn — every user-role message is
a `<tool_response>` block (tool results the harness re-injects as user turns).
The harness's live-context compaction (`context_manager.compact_chat_context`)
popped messages from the FRONT to fit the token budget, which removed the
original user prompt first. Once a long tool loop crossed the compaction
threshold (~98k tokens, `CONTEXT_COMPACTION_THRESHOLD_TOKENS`), the outgoing
request had only assistant/tool turns and the template rejected it. This was
intermittent by design: it only fired on runs whose conversation grew past the
threshold mid-tool-loop, which is why short repro tasks succeeded.

**Fix (2026-12-12).** `compact_chat_context` now (1) truncates oversized
payloads BEFORE dropping any messages, with a small undershoot margin so a
truncated message is kept rather than discarded by an off-by-one; (2) never
drops a genuine (non-`<tool_response>`) user turn; and (3) appends a minimal
continuation user turn if trimming would otherwise leave the request with no
user message. Regression tests:
`test_redesign.ContextManagerTests.test_compaction_never_drops_the_genuine_user_turn`
and
`test_compaction_injects_continuation_when_no_user_turn_remains`.

**Second defense (2026-12-13).** The error recurred once AFTER the compaction
fix was committed — the failure log showed "Compaction applied" immediately
before the 400, yet the guard had preserved a genuine user turn. Some other
route to serialization (session replay, instruction prepending, an unusual
incoming shape) can still produce a user-less aggregate, and per-message
hooks (`message_preparer`) cannot inspect request shape. `pipeline.py` now
also has `apply_user_query_guard`, installed at the same `build_client`
chokepoint: it patches the PER-REQUEST aggregate prep
(`_prepare_messages_for_openai`) and appends a continuation user turn (with a
warning log) when no prepared user dict is a genuine query. Regression tests:
`test_redesign.UserQueryGuardTests`. If the warning
"outgoing request had no genuine user message" appears in harness logs, the
run survived via the guard — find which path produced the shape by inspecting
that step's message history.

**If it recurs.** Check `litellm` logs for the `litellm_call_id` and the
harness trace for the failing step's message roles. A request whose only user
turns are `<tool_response>` blocks means compaction (or an unusual incoming
shape) removed the real prompt again — inspect `compact_chat_context` first,
then confirm whether the guard's warning fired. Models with permissive
templates (no user-query guard) will not surface this; the basalt/Qwen4
template does.

## Failure mode: "Unterminated string starting at: line 1 column N" (400)

Observed 2026-12-13 on `local/spark-qwen4-35b-a3b-basalt` during a durable
run: step 2 failed with

```
Error code: 400 - litellm.BadRequestError: OpenAIException -
Unterminated string starting at: line 1 column 85 (char 84)
```

**Root cause.** NOT a messaging bug in the request the harness sent. Step 2's
model generation hit the output token cap (basalt engine log: `tg=4096 ...
end=length` at the exact failure time) *in the middle of a tool call's
arguments JSON* — a `write_file` call carrying a whole document as its
`content` argument. The truncated call was recorded as an assistant turn.
The MAF OpenAI client passes a non-mapping `arguments` string through
verbatim, so every subsequent request replayed the broken call; the basalt
runner's frontend re-parses historical `tool_calls` arguments (`json.loads`)
to feed its chat template and returned the raw Python JSON error as a 400.
The char/column in the message names a position in the ASSISTANT'S OWN
historical arguments, not in anything new — which is why the error looks
like a corrupted request but is a poisoned replay.

**Fix (2026-12-13).** `pipeline.py` gained `sanitize_truncated_tool_calls` +
`apply_truncated_tool_call_repair`, installed via the client's
`message_preparer` hook at the single `build_client` chokepoint: any
assistant tool call whose string arguments are not valid JSON is replaced
with a valid-JSON stand-in (`{"_truncated": true, "_note": ...}`) naming the
tool, so the request stays parseable and the model can retry the call with
smaller output. A warning (`repaired N truncated tool-call argument(s)`) is
logged per affected message. Regression tests:
`test_redesign.TruncatedToolCallRepairTests` (4 tests).

**Related, still open.** The truncation itself is a symptom of large
tool-call payloads vs the output budget (see
agent-framework-output-truncation notes): a `write_file` step whose content
exceeds `TASK_MAX_OUTPUT_TOKENS`/`GENERATOR_MAX_OUTPUT_TOKENS` will still
truncate — the repair just keeps that from killing the whole task. If the
warning fires repeatedly for the same tool, split the work in the plan or
raise the output budget.

**If it recurs.** Grep the runner logs for `end=length` at the failure
timestamp to confirm a length-capped generation, and the harness logs for
`repaired ... truncated tool-call` to confirm the repair fired. If the 400
still appears with the repair active, the broken arguments are being
produced outside the `build_client` client path.
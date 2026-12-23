# Pipeline stages: triage, planner, estimator, generator, evaluator

Every Agent Framework run uses the stage boundary defined in
`agent-framework-service/pipeline.py`. Each stage is a separate MAF `Agent`
with its own model, context window, tool set, and budgets. Intake, planning,
estimation, execution, and verification therefore do not share mutation
capability or rely on one undifferentiated completion claim.

There are two orchestration shapes:

- `POST /chat` and `POST /route` call `run_pipeline`, which runs one plan, one
  generator invocation against that plan, and one evaluator invocation.
- `POST /tasks` and the operator `/platform/tasks` path use `TaskRunner` for a
  monolithic run, or the **platform orchestrator** for a multi-step plan (see
  [agent-task-routing.md](agent-task-routing.md)). The orchestrator runs the
  intake stages up front (triage → planner → estimator), writes the plan to
  PG/vector, then fans each step out as its own Hatchet child task.

| Stage | Role | Tools | Iterations | Time budget | Output tokens | Context window |
|---|---|---|---|---|---|---|
| Triage | Classify the request (answer / atomic / decompose) and rate clarity | none | 1 | 60s | 1024 | 32768 |
| Planner | Analyse the request, produce a structured plan | none | 1 | 120s | 2048 | 32768 |
| Estimator | Forecast the plan's duration / token cost / overrun risk before any run | none | 1 | 60s | 1024 | 32768 |
| Generator | Execute the plan | full MCP tools, including browser | up to 12 outer iterations | `/chat`: 1800s; task step: 600s by default | 4096 | 49152 |
| Evaluator | Verify plan steps against execution evidence | none | 1 | 300s | 2048 | 32768 |

## Intake stages (triage and estimator)

Two lightweight, tool-free stages run at the **front** of the platform path,
before any durable run is committed. This is the "front-loaded estimation"
pattern newer harnesses use: route and forecast first, then spend.

### Triage

The "identify a request" agent. It classifies the raw request into
`answer` (the chatbot can reply directly), `atomic` (one bounded tool task), or
`decompose` (multi-step / vague, route to the planner), and returns a `clarity`
rating plus, when useful, a `confirm_with_user` question and a suggested
step breakdown. Its output is a `TRIAGE: {...}` JSON object parsed by
`_parse_triage`. A `decompose` verdict with non-high clarity and a confirm
question triggers the **confirm-back gate**: the platform returns
`awaiting_confirmation` with the question and suggested steps instead of
launching a long run blind, so a vague ask becomes a scoping conversation
rather than a stall. Set `PLATFORM_CONFIRM_BACK=0` to disable.

### Estimator

The estimator forecasts the authored plan's total duration, token cost, and
overrun risk **at intake, before any gateway run launches**, so the routing and
the client surface a real forecast ("~Ns, ~N tokens, overrun risk low/medium/
high"). Its output is an `ESTIMATE: {...}` object parsed by `_parse_estimate`
and attached to the task's `estimate` field. Estimation is advisory: an
unparseable or timed-out estimate never blocks a submit. In the durable
`run_pipeline` path it is a separate opt-in stage between planner and generator
(`PIPELINE_ENABLE_ESTIMATOR=1`).

## Planner

Pure reasoning. It turns the user's request into a structured plan: a JSON
array of step objects `{"step": int, "title": str, "detail": str, "tools": [str]}`
emitted after a `PLAN:` marker. Its prompt forbids inventing verification or
self-check steps for simple requests (each step costs a full model round
trip) and enforces a token-budget split when a request needs both content
extraction and a derived write-up.

`run_planner_stage` re-prompts until `parse_plan` succeeds, so the generator
never executes an unstructured planner response. Malformed planner output is
repaired or retried there, not downstream.

## Generator

The executor — the stage that actually does the work. For each plan step,
`task_runner._execute_step` builds a step prompt (`_build_step_prompt`)
containing:

- the original request under `## Original Request`
- the full plan with `✓` / `→` / `·` markers on completed / current / pending steps
- the current step's title, detail, and expected tools
- previous completed steps' outputs (capped at `STEP_OUTPUT_CONTEXT_CHARS` =
  8000 chars each)
- any pending user intervention

The generator runs with full tool access (the Ubuntu MCP and Browser MCP
capabilities plus allowed local Agent Framework tools) and is told to follow
the plan in order, retry a failed tool once with a different approach, track
progress via the todo list, and summarize when done. Its harness loop is
bounded by `GENERATOR_MAX_ITERATIONS` (default 12). In the durable runner, one agent
invocation is still made for each step, so this loop budget is renewed at
that step boundary. The separate
`HARNESS_MAX_FUNCTION_ITERATIONS` budget bounds model/tool roundtrips inside
one agent invocation.

For synchronous `/chat` and `/route` runs, `GENERATOR_CONFIG.max_seconds`
(1800s) is the generator ceiling. A durable task instead wraps each individual
step in `asyncio.timeout(TASK_MAX_STEP_SECONDS)` (600s by default). The task
also has a seven-day total budget by default, so a multi-step project can remain
active much longer than one generator invocation.

## Evaluator

Verification only, deliberately tool-free: it receives the plan and execution
evidence. For a synchronous run that evidence is the generator output; for a
durable task it is the bounded composition of completed step outputs. It marks
each step PASSED / PARTIAL / FAILED, ending with
`VERDICT: PASS|PARTIAL|FAIL` plus a brief summary. It cannot mutate state
while verifying, and a claim that cannot be verified from the provided
evidence must be marked PARTIAL rather than assumed true.

## Stage isolation and tracing

- `run_pipeline` keeps a separate stage session under
  `_pipeline_stage_contexts` in the parent durable session. The parent
  conversation seeds each stage on first use, while planner, generator, and
  evaluator context stay separate.
- `TaskRunner` creates isolated `{session_id}:{stage}` session objects while
  executing and stores authoritative progress in `_task`. Stage-session
  objects are not independently persisted there; the durable task state,
  plan, step outputs, working context, and verdict are the checkpoint.
- Stage and step events are emitted under the same `run_id`:
  `run_pipeline` uses `stage_start` / `stage_finish` style events, while the
  durable runner adds `planner_finish`, `step_start`, `step_finish`,
  `step_error`, and `evaluator_start`. See
  [tool-chain-logging.md](tool-chain-logging.md).
- All stages use the same resolved model unless per-stage overrides are set
  (`PLANNER_MODEL` / `GENERATOR_MODEL` / `EVALUATOR_MODEL` / `ESTIMATOR_MODEL` /
  `TRIAGE_MODEL` env vars in `app.py`; the default is the harness-resolved
  model). Pointing `TRIAGE_MODEL` / `ESTIMATOR_MODEL` at a fast model keeps the
  intake stages off a heavy single-slot generator's serialized queue.

## Tuning knobs

| Env var | Default | Applies to |
|---|---|---|
| `GENERATOR_MAX_ITERATIONS` | 12 | generator tool-loop iterations per step |
| `GENERATOR_MAX_OUTPUT_TOKENS` | 4096 | generator output cap per step |
| `PLANNER_MODEL` / `GENERATOR_MODEL` / `EVALUATOR_MODEL` | resolved model | per-stage model override |
| `TRIAGE_MODEL` / `ESTIMATOR_MODEL` | planner model | intake-stage model override |
| `PIPELINE_ENABLE_ESTIMATOR` | off | enable the estimator stage in `run_pipeline` |
| `PLATFORM_ORCHESTRATION` | auto | force `off`/`always` platform step fan-out |
| `PLATFORM_CONFIRM_BACK` | 1 | triage confirm-back gate for vague decompose asks |
| `HARNESS_REASONING_BUDGET_TOKENS` | 8192 | per-request reasoning budget (see below) |
| `HARNESS_MAX_FUNCTION_ITERATIONS` | 40 | inner tool-call budget (see [harness-invocation-budget.md](harness-invocation-budget.md)) |
| `TASK_MAX_STEP_SECONDS` | 600 | task-runner per-step timeout (`asyncio.timeout` wrapper) |
| `TASK_MAX_TOTAL_SECONDS` | 604800 (7 days) | entire durable task deadline |
| `TASK_MAX_OUTPUT_TOKENS` | 4096 | task-stage completion budget passed by `app.py` |

Stage prompts and budgets live in `pipeline.py` (`TRIAGE_CONFIG`,
`PLANNER_CONFIG`, `ESTIMATOR_CONFIG`, `GENERATOR_CONFIG`, `EVALUATOR_CONFIG`);
the intake routing, orchestration fan-out, and progress aggregation live in
`platform_tasks.py`; durable per-step prompt composition and checkpoints live in
`task_runner.py` (`_build_step_prompt`, `_checkpoint`). Stage prompts are
first-class, testable agent files under `agents/<stage>.agent.md` (loaded by
`agent_loader.load_instructions`, deduped via `agents/_shared-ops.md`).
The image bakes these files, so a Compose rebuild and recreation are required
for changes to take effect.
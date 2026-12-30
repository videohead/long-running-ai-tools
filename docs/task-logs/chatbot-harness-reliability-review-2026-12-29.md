# Chatbot Harness Reliability Review

Review date: 2026-12-29 local time; inspected runtime events extend into
2026-12-30 UTC. This is a read-only production investigation, not a deployment
or a benchmark. Only this review note was added. Existing source changes were
left untouched.

## 1. Executive verdict

The current system does not demonstrate dependable long-running project work.
It can perform useful operations, and an older run produced substantive game
implementation work, but recent evidence is dominated by routine tool errors,
hard stops, and incomplete verification. An occasional historical success is
not evidence of present reliability.

The user's expectation is reasonable: after an unavailable command or malformed
invocation, the agent should choose another permitted approach and continue
within a bounded recovery budget. Here, the generator is instructed to do that,
but the runner prevents it for errors classified as non-retryable. Missing
executables are classified as security violations. This confuses failure of one
operation with failure of the user's objective.

Do not add more MCP servers, stages, or memory layers now. Selectively simplify:
retain authenticated chat, inference routing, durable identity and supervision,
but give one execution loop ownership of task recovery. Compare a corrected,
simpler current executor against a pinned established coding harness before
committing to further custom-harness investment. Neither longer timeouts nor a
stronger model alone repairs the observed contracts.

## 2. Architecture model

```mermaid
flowchart TD
    User[Browser] --> Chat[Chatbot and authentication]
    Chat --> ChatDB[(Chat PostgreSQL)]
    Chat --> LLM[LiteLLM and model providers]
    Chat -->|ordinary delegated work| Task[MAF durable task runner]
    Chat -->|operator delegated work| Intake[Triage, plan, estimate]
    Intake --> Gateway[Task Gateway and Hatchet worker]
    Gateway -->|agent_v1 child| Task
    Task --> Planner[Tool-free planner]
    Planner --> Executor[Tool-enabled generator]
    Executor --> Verify[Tool-free evaluator]
    Executor --> Ubuntu[Ubuntu MCP]
    Executor --> Browser[Browser MCP]
    Ubuntu --> Host[Host filesystem and Docker socket]
    Task --> Sessions[Session API]
    Task --> Memory[Scoped memory API]
    Sessions --> Vector[(Agent PostgreSQL / pgvector)]
    Memory --> Vector
    Planner --> LLM
    Executor --> LLM
    Verify --> LLM
```

The deployment is single-host Docker, not a distributed cluster. Chatbot owns
conversation and presentation; MAF owns execution; MCP services own effects;
Gateway/Hatchet owns platform admission and supervision. Source and images are
managed by separate Compose projects and the root stack script. Traefik and
model-serving deployments have separate ownership.

Planner/evaluator stages cannot mutate host state. The generator can. Task
state is checkpointed around lifecycle and step boundaries, with immediate
failure-event checkpoints; this is not an atomic transaction with host effects.
Semantic memory supplements task state, not execution authority. Chat auth and
internal service credentials are separate trust boundaries. Host-root and
Docker-socket access remain host-equivalent privileges despite a read-only
container root filesystem.

## 3. Verified facts

| Claim | Evidence | Confidence |
| --- | --- | --- |
| Missing executables become `SecurityViolation`, including `systemctl`. | [Ubuntu command validation](../../ubuntu_mcp_server/server/main.py#L528); live task `6697b468c0744b14914f04a8f5de5018` | High |
| The first non-retryable tool failure stops the step; failed steps stop the task by default. | [Task runner](../../agent-framework-service/task_runner.py#L911); [intentional regression test](../../agent-framework-service/test_task_runner.py#L273); runtime failure events | High |
| The generator is told to correct arguments or choose a different approach after failure. | [Generator instructions](../../agent-framework-service/agents/generator.agent.md#L10) | High |
| Recovery counts are keyed by tool name, not the failed operation. Three different failures through `execute_command` can exhaust the same allowance. | [Failure hook](../../agent-framework-service/task_runner.py#L867); task `918a807ca64a4d7d8a2eca83c542f287` | High |
| Multi-step platform intake plans and estimates before submitting MAF child tasks, which plan again. | [Platform intake](../../agent-framework-service/platform_tasks.py#L739); child `planner_retry` events | High |
| Live compaction truncates payloads and can drop older messages; task-stage sessions are recreated rather than persisted. | [Context manager](../../agent-framework-service/context_manager.py#L412); [stage sessions](../../agent-framework-service/task_runner.py#L1486) | High for behavior; impact on any particular failure unproven |
| Play Platform's registered profile incorrectly says no implementation or containers exist. | [Project profile](../../agent-framework-service/project_profiles.py#L167); running `play-platform-web-1`, session-service and other containers; existing TagVerse directory | High |
| Restart recovery preserves task state but pauses orphaned tasks for review; it is not uninterrupted autonomous continuation. | [Orphan sweep](../../agent-framework-service/app.py#L2295) | High |
| Checkpoint exceptions are logged and swallowed. | [Checkpoint implementation](../../agent-framework-service/task_runner.py#L1500) | High for code; no new loss incident demonstrated |
| Host control has a read-write host-root mount and Docker socket. | [Ubuntu Compose](../../ubuntu_mcp_server/docker-compose.yml#L29) | High |

### Evidence inventory

All 30 retained chatbot log files were searched: 222 delegation events,
168 distinct reports after deduplicating identical `(chat, run, result)` tuples.
This is not 168 independent tasks: separate delegations can share a turn, and
the same result can be reported repeatedly. Logged tool bodies are truncated.
Seven distinct reports explicitly carried PASS; these described read-only work.

Read-only SQL inspection of `agent_sessions` found 183 retained `_task` records:

| Execution status | Evaluator verdict | Count |
| --- | --- | ---: |
| completed | PASS | 31 |
| completed | PARTIAL | 36 |
| completed | FAIL | 23 |
| completed | absent | 1 |
| failed | absent | 62 |
| cancelled | absent | 15 |
| paused | absent | 15 |

All 31 PASS objectives were inspected. Sixteen were no-tool acknowledgements or
probes; the other fifteen were read-only inspection/counting/research, including
child steps of ultimately unsuccessful parent requests. Some inspection tasks
also wrote semantic memory, but none establishes a verified software delivery.

The 116 retained `_platform_task` snapshots include 5 `verified/PASS`,
12 `partial/PARTIAL`, and 53 failed (40 without verdict, 13 FAIL). The other
46 are admitted, executing, routing, awaiting confirmation, paused, or cancelled.
Four of the five verified parents are acknowledgement probes; the fifth counts
bytes and headings. These are latest retained session snapshots, not a complete
immutable history: new turns can replace previous state. Test traffic, child
tasks, overwrites, and unrefreshed status projections prevent a defensible
user-level success-rate calculation.

### Recent failure traces

| UTC time | Task / run | Observed result |
| --- | --- | --- |
| Dec 29 22:49-22:54 | `063ed4ccbc24464f83254120cbcad640` | Pipe rejection, missing target directory on write, then step timeout at 600.4 seconds; task failed after 632.1 seconds. |
| Dec 29 23:35-23:36 | `6697b468c0744b14914f04a8f5de5018` | Planner format retry, then unavailable `systemctl`; immediate task failure after 76.9 seconds. The outer chat model had introduced systemd inspection into the delegated request. |
| Dec 30 00:01-00:03 | `ff2c813a33f54d3f85fbc99e1fdb6f07` | Retried planner, then two completed inspection steps and PASS after 138.1 seconds. This is a successful child, not the entire investigation. |
| Dec 30 00:05-00:06 | `918a807ca64a4d7d8a2eca83c542f287` | Two semicolon rejections and a Python `NameError` consume the tool-level retry budget. The parent investigation fails at step 2. |

### Actual useful work

On Dec 21, Kimi task `0b793bee6818425aba148199cc44c69a` completed four
steps for TagVerse and received PARTIAL. Its directory currently contains source,
tests, manifests, documentation, and compiled output. This confirms an artifact
exists, not that the current checkout passes tests or that every current byte
was produced by that run. The [historical comparison](harness-vs-copilot-complex-task-2026-12-21.md)
records a successful TypeScript check. That check was not rerun in this review.

Audiobrain continuation `c27d282a5a944331b55b0d4c3b2184d3` on Dec 12 records
substantial sidebar fixes, but remains PARTIAL with missing or incomplete
validation. Neither old example is evidence of dependable behavior today.

## 4. Contradictions and unknowns

- Prompt: correct tool failures. Runtime policy: terminate immediately for
  missing commands. The test explicitly enshrines this contradiction.
- The historical Dec 21 report first attributes failure to model speed, corrects
  that to harness context management, then later again calls speed dominant.
  Its observations are useful; its overall causal verdict is not reliable.
- Current context compaction exists, so the old claim of wholly unbounded
  context is stale. Compaction is lossy, but these logs do not prove MCP transport
  leaked secrets or that compaction caused the recent `systemctl` failure.
- Five checked deployed harness files matched workspace hashes. The runner
  differs only by a local addition retaining tool error classes; the fail-fast
  behavior reviewed here is the same. Other pending changes were not deployed
  or reverted during this review.
- The baseline does not capture all newer triage/estimate/child orchestration.
  Current implementation takes precedence.
- Public ingress authorization, browser-session isolation, backup restoration,
  cancellation of in-flight effects, stale-worker fencing, actual token/cost
  ceilings, and end-to-end restart behavior were not penetration-tested or
  failure-injected. Internal platform routes accept caller-supplied subjects;
  direct-task auth is conditional on `agent_v1`. Effective exposure must be
  checked at ingress before broadening access.
- Retained active-looking platform snapshots were not assumed to be genuinely
  running; projection freshness and actual worker ownership remain unresolved.

## 5. Findings

| ID | Severity | Boundary / evidence | Consequence | Recommendation |
| --- | --- | --- | --- | --- |
| F1 | High | MCP error classification -> task-runner abort; recent `systemctl` trace | One recoverable capability mismatch ends the user's entire task. | Distinguish forbidden action, unavailable executable, invalid arguments, transient transport failure, and uncertain side effect. Never retry the forbidden action; allow a different authorized approach for capability errors. |
| F2 | High | Runner retry accounting; `918a...` | Different correctable mistakes share one tool counter and kill the parent. | Bound recovery by failed operation and total no-progress budget; preserve an explicit chance to change approach. Do not globally disable fail-fast. |
| F3 | High | Checkpoint exceptions and restart-paused runner | Durable storage is weaker than autonomous long-running execution; effects can outlive failed or unpersisted state. | Stop new mutations when durable writes fail; reconcile in-flight effects before resuming; establish one task owner and test restart handoff. |
| F4 | High | Host root/socket; subject-bearing internal APIs | Broadening tool access or removing policy can enlarge host compromise risk. No exploit was demonstrated. | Keep denied actions denied; isolate repo workspaces and use narrowly authorized deployment operations. Verify ingress binding before expansion. |
| F5 | Medium | Platform plan/estimate -> child MAF planner; repeated planner retries | More model round trips, output-format failure points, and context handoffs before useful work. | Execute already-authorized typed steps directly; retain one planning owner and optional planning for genuinely complex tasks. |
| F6 | Medium | Stale profiles, lossy context, bounded evaluator evidence | The agent can be misled or unable to prove its own work despite tool availability. | Validate profiles against runtime; retain objective, decisions, tool outcomes and evidence references across compaction. Gate completion on deterministic checks. |
| F7 | Medium | PASS inventory dominated by probes; FAIL with completed execution | Health and acknowledgements do not measure useful project success. | Track end-to-end accepted work, human interventions, lost work, recovery, cost and time separately from execution status. |

## 6. Scorecard

Scores are 1 (weak) to 5 (strong), following the repository rubric; not a
benchmark ranking against other harnesses. Unknown gates lower confidence.

| Dimension | Score | Evidence and rationale |
| --- | ---: | --- |
| Boundary clarity | 3 | Chat/MCP/model separation is clear, but parent and child planning overlap. |
| Security and least privilege | 2 | Credentials/policy exist; host-equivalent mounts and caller-supplied internal identities require stronger containment. |
| Reliability and recovery | 2 | Checkpoints and supervision exist; ordinary failures terminate runs and restart recovery needs review. |
| Data ownership and lifecycle | 3 | Session and memory APIs own stores; effects are not atomic with checkpoints, restore unverified. |
| Operability | 3 | Health, Compose and stack tooling work; deployed/source drift and stale projections complicate diagnosis. |
| Observability | 3 | Correlated runtime events and task records enabled this review; truncation and latest-state overwrites limit attribution. |
| Evolvability | 3 | Components are replaceable in principle; behavior spans tool schemas, policy, runner and prompts. |
| Performance and efficiency | 2 | Serial intake/replanning and multi-minute read-only runs; context budgets exist but do not establish efficiency. |
| Testability | 3 | Focused tests exist, including one that protects the wrong recovery behavior; realistic delivery/restart gates are missing from this evidence. |
| Complexity proportionality | 2 | Multiple supervisors and model stages are not justified by demonstrated end-to-end success. |

## 7. Options

| Option | Benefits | Costs and risks | Migration / rollback | Acceptance |
| --- | --- | --- | --- | --- |
| Harden current architecture | Smallest immediate change; preserve all contracts. Fix F1/F2, profiles and evidence. | Retains custom-loop maintenance and nested-stage overhead. No new infrastructure. | Pin old image; canary corrected result/recovery contract behind a route flag; keep old sessions readable. | Recovery and end-to-end gates below pass; security denials still enforced. |
| Selective simplification (recommended) | Preserve chat, auth, LiteLLM, task IDs, memory and supervisor; give one executor ownership of tool loop and recovery. Compare simplified MAF with an established harness. | Adapter and event/status mapping required; model compatibility and restart semantics must be measured. One candidate executor image, not another broker/database. | Route only new opt-in tasks to candidate; leave active legacy tasks on their owner. Roll back routing for new tasks, reconcile candidate effects before retry. | Better verified completion and lower intervention rate on identical task/model/budget trials; no duplicate mutations after restart. |
| Strategic redesign | Dedicated isolated workspaces and a unified execution service can support stronger future isolation or fleet requirements. | Highest migration, operating and security-review cost; no present evidence requiring Kubernetes or a new queue. | Parallel service with explicit state import/export and versioned contracts; migrate only completed sessions initially. | Consider only if isolation/concurrency requirements cannot be met by selective simplification. |

The [linked directory's ranking](https://ryanalberts.github.io/best-of-Agent-Harnesses/faq/)
uses relevance and GitHub stars, not a controlled task-success benchmark.
MCP tools, orchestration frameworks, and complete coding harnesses are different
categories. Installing more entries is not cumulative reliability.

[OpenHands SDK](https://docs.openhands.dev/sdk) is a relevant first candidate:
its documented agent server, coding tools, context compression and Docker
workspace option fit backend execution. [OpenCode](https://opencode.ai/docs/server/)
is a second candidate with sessions, tools, permissions and event APIs; its
documented API surface includes experimental routes, so pin and test a version.
These are shortlist choices, not proven winners here. No candidate was installed
or benchmarked, and none should be assumed to resume non-idempotent host effects
safely merely because it persists conversations.

## 8. Recommendation

Choose selective simplification with immediate, narrow recovery hardening.
Do not discard the chatbot or durable history; replace or simplify the execution
owner behind them. Keep Hatchet only as one supervisor, not as a reason to run
another planning pipeline for every step. Preserve browser and specialized MCP
access where needed; ordinary repo read/edit/test work should use a coherent
workspace toolset with explicit environment capabilities.

This wins because the observed failures are contract and recovery failures,
not evidence that another memory service or more tools are needed. A model
mistake should cost one corrected operation, not an entire project run. A
security denial remains a denial, and an uncertain prior mutation must be
inspected before retrying.

Reverse this recommendation if the corrected current executor matches the
established candidate on representative delivery and restart tests at acceptable
cost. Prefer the candidate if it materially improves verified completion while
retaining local/OpenAI-compatible models and controlled host/browser work.

### Scoped projects and periodic work

The owner's intended workflow is a defined project that the chatbot advances
every few hours. That is a coherent product goal, not inherently feature creep.
Separate the project contract from the periodic trigger:

1. Define the objective, deliverables, non-goals, constraints, permitted effects
  and acceptance checks once in versioned project files. Give each work item a
  stable identity and retain the overall project objective across attempts.
2. Keep durable completed, pending and blocked work, with evidence references
  and the next eligible action. A failed attempt must not erase prior progress
  or silently reset the project.
3. Prove one bounded work cycle can inspect current state, implement, test,
  recover from an ordinary tool error, and checkpoint. Then prove a second
  cycle continues it after interruption without duplicated effects.
4. Only then add the every-few-hours trigger through the existing supervisor,
  subject to verifying its scheduling and ownership contract. Do not add a
  second queue or scheduler service just for this cadence.

The trigger should wake the existing project, select eligible unfinished work,
and enforce one active owner, a cycle budget and a project-level spend limit.
It should skip completed projects and blocked items. Repeated identical failures
require new evidence, an environment fix or human input, not another unchanged
submission. Ambiguous prior effects must be reconciled before another mutation.
Tool recovery happens within a cycle; the multi-hour timer is not its substitute.

Success means verified progress over successive cycles with no manual command
coaching, no loss of state and no unauthorized or duplicate effects. The project
can remain active for days even though individual work cycles are bounded.

## 9. Roadmap

| When | Action / owner | Dependencies | Acceptance criteria |
| --- | --- | --- | --- |
| Now | Harness/MCP owners fix F1/F2 behind a canary flag; do not expand tools. | Error contract and existing runner tests. | Missing executable -> permitted alternative succeeds; malformed arguments -> corrected call succeeds; forbidden action cannot execute or be bypassed; repeated unchanged failure stops. |
| Now | Operator verifies project profiles and records image/config revisions. | Running-service inventory; preserve pending edits. | Play Platform no longer claims no runtime; exact image, model, policy and prompt versions accompany every measured run. |
| Next | Executor owner removes redundant planning from typed child steps and evaluates simplified MAF versus one pinned candidate. | Isolated copied repos, same model/settings and budgets, no deployment secrets. | Complete implementation, tests, interruption recovery and final evidence tasks with no manual command coaching. |
| Next | Supervisor owner tests checkpoint loss, cancellation and restart reconciliation. | Durable event/effect record, ownership fencing or equivalent exclusion. | No new mutation after lost persistence/ownership; no duplicate external effect on resume; a refreshed client recovers the same run. |
| Later | Expand task scope only after repeated delivery success. | Passing gates and rollback drill. | Suggested initial gate: at least 8/10 representative tasks accepted on each of three rounds; zero false-success claims or unauthorized effects. Owner may require a higher threshold. |

## 10. Validation plan

No live mutation, model trial, test suite or failure injection was run during
this review. Evidence came from retained logs, read-only SQL, source, deployed
file hashes, container inventory and a read-only artifact directory listing.

Proposed tests must run in the repository's isolated Docker test infrastructure:

1. Reproduce unavailable `systemctl`, then complete the Docker inspection through
   another permitted call in the same task. Assert the rejected executable was
   never run and the overall objective was retained.
2. Reproduce syntax/path errors; distinguish changed strategy from repeated
   identical calls. Assert retry accounting does not conflate unrelated operations.
3. Make a real source change with a failing test, repair it, and produce passing
   test output and a diff. An evaluator narrative alone does not satisfy this gate.
4. Interrupt after a successful mutation but before the next checkpoint; restore
   and reconcile without applying that effect twice. Interrupt model/provider
   connectivity separately from the executor and supervisor.
5. Force checkpoint writes to fail and cancel during a tool call. Verify mutation
   admission stops, uncertainty is explicit, and recovery inspects prior effects.
6. Drive context past its limit. Preserve the objective, current plan, unresolved
   failures and evidence references; test tool-call/result pairing across compaction.
7. Rehearse new-task routing, same-session reattachment, candidate rollback and
   database restore in an isolated copy. Do not switch execution owners mid-task.

Record verified parent completion, intervention count, edits/tests, recovery
outcome, elapsed time, tokens/cost, and rejected actions. Run both executors on
the same tasks, snapshots and model first; vary the model separately. Do not use
acknowledgement probes or aggregate child PASS counts as delivery metrics.

## 11. Questions for the owner

These change candidate selection, not the diagnosis:

- Is using local and remote models interchangeably a hard requirement?
- Should long-running agents deploy to live services autonomously, or prepare
  tested changes and request approval before deployment?
- What interruption-free task duration, cost ceiling and verified completion
  rate make the system worth keeping?

The existing requirement already establishes the essential bar: finish useful
project work, recover from ordinary mistakes, and preserve progress over time.
The reviewed system has not yet demonstrated that bar consistently.
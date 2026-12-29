# Long-Running Project Work

Core Services is a platform for using long-running chat sessions to implement
real project work. A session is not just a transcript: it is the durable
coordination context for planning, changing files, running tools, validating
results, and continuing work after interruptions.

The platform is optimized for bounded projects on one host. It is not a general
web-chat demo, and a successful model response is not treated as proof that
work was completed.

## What a project-work session means

A project-work session:

1. keeps one chat's identity, selected model, run IDs, and task state together;
2. resolves an optional project profile such as `@audiobrain` to a stable
   project ID, canonical path, instruction files, and validation strategy;
3. breaks implementation work into plan steps;
4. gives an isolated generator access to approved host and browser tools;
5. checkpoints progress outside the model context;
6. verifies changes and validation output before claiming completion;
7. preserves enough state for a later turn to inspect, continue, or recover the
   work.

Chats are independent. Opening a new chat does not cancel a task in another
chat, and the selected model is scoped to that chat.

## Two levels of durability

The normal Agent Framework task path provides durable session state and step
checkpoints. It can preserve partial work, expose task status, and resume the
same session, but it is still supervised by the Agent Framework process.

The platform path adds Task Gateway and Hatchet supervision. Gateway admission,
identity, idempotency, mapping, and audit events live outside the agent run;
Hatchet owns queueing, worker assignment, attempts, recovery, and authoritative
terminal state. The worker supervises the same Agent Framework task contract;
Hatchet does not replace its planner, generator, evaluator, or MCP access.

Configured platform operators enter the platform path automatically for
delegated work. `/durable` is the explicit operator command for the same
supervised path. Other users retain the legacy Agent Framework task path until
cutover policy changes.

## Request lifecycle

```mermaid
sequenceDiagram
    participant User
    participant Chat as Chat session
    participant AF as Agent Framework
    participant GW as Task Gateway / Hatchet
    participant Tools as Host / Browser MCP
    participant Verify as Tests and evidence

    User->>Chat: implementation request
    Chat->>AF: delegate with chat, model, and run IDs
    alt configured platform operator
        AF->>GW: admit idempotent platform task
        GW->>AF: supervise inner durable task
    else standard path
        AF->>AF: submit Agent Framework task
    end
    AF->>AF: resolve project and retrieve scoped context
    AF->>AF: plan bounded steps
    loop until complete or stopped
        AF->>Tools: perform one authorized step
        Tools-->>AF: structured result
        AF->>AF: checkpoint step and working context
    end
    AF->>Verify: run profile-defined validation
    Verify-->>AF: actual output and exit evidence
    AF->>AF: evaluate request against evidence
    AF-->>Chat: verified, partial, failed, or incomplete
    Chat-->>User: report evidence and next action
```

The UI remains responsive while the task is running, displays progress from
polling, and can keep polling for up to 24 hours. Network hiccups do not imply
that server-side work stopped. The session is persisted, so a later request can
inspect the task before deciding whether to retry or continue.

## Planning, execution, and evaluation

Every Agent Framework run separates reasoning from mutation and verification:

1. The **planner** has no tools and produces a structured, validated plan.
2. The **generator** is the only stage with host/browser tool access. A
   long-running task invokes it separately for each plan step.
3. The **evaluator** has no tools and verifies each step from the plan and
   generator evidence, returning `PASS`, `PARTIAL`, or `FAIL`.

The durable task runner checkpoints after every generator step. It carries a
bounded portion of prior step outputs into the next step, retrieves scoped
memory for planning and each step, and records model usage, timings, tool
results, working context, and evaluator state in the same durable session.

The synchronous `/chat` and `/route` compatibility endpoints use the same stage
agents in a single planner → generator → evaluator pipeline. `/tasks` and the
Hatchet-supervised platform path use step-by-step generation so one completed
step remains recoverable even when later work fails or is interrupted.

See [pipeline-stages.md](pipeline-stages.md) for prompts, budgets, timeouts,
stage isolation, tracing, and tuning variables.

## Request quality

Give the agent enough information to perform and verify the work:

```text
/durable Update @PROJECT documentation to match the current implementation.
Read its instruction files first, edit the source-controlled files, use the
profile's Docker validation strategy, and report changed files plus actual test
results. Do not claim success if validation cannot run.
```

A good request states:

- the project, preferably with a stable profile tag;
- the outcome, not merely the area to inspect;
- allowed or forbidden mutation scope;
- required tests, builds, or live checks;
- whether partial completion is acceptable;
- constraints on external effects, secrets, or destructive actions.

See [structured-task-cookbook.md](structured-task-cookbook.md) for copyable
examples and direct Task Gateway contracts.

## Completion contract

A request is complete only when the final report identifies:

- the requested outcome and the files or resources changed;
- commands or tools actually run;
- test, build, API, browser, or filesystem evidence;
- remaining limitations, partial effects, or follow-up work.

The following are not completion:

- an HTTP 200 response;
- a model saying that a change was made;
- planner todos without verified outputs;
- a transient UI disconnect;
- a model fallback that produced a generic answer instead of the requested
  report.

If effects may already have occurred, the system must say so. Do not blindly
retry a timed-out, failed, or partially completed task; inspect the same
session and project state first.

## Recovery after interruption

A checkpoint is durable state, not an atomic transaction for external work.
The generator may write a file, change a container, interact with a browser, or
call an external API before the completed-step checkpoint is persisted. The
recovery path must therefore distinguish a safe completed step from an
interrupted step whose effect is ambiguous.

Before continuing after a timeout, worker replacement, cancellation, or lost
terminal report:

1. inspect the task and project associated with the same chat/run lineage;
2. identify the interrupted step and whether it had access to mutation tools;
3. inspect the actual project, service, browser, or API state for the intended
   postcondition;
4. prefer an idempotent operation that recognizes already-applied state;
5. record confirmed effects and continue from a safe boundary instead of
   replaying the whole step blindly.

A cancellation request means the supervisor asked execution to stop. It does
not prove that an in-flight tool was stopped or that any effect was rolled
back. Likewise, a delivery failure or an `unknown` status is not evidence of
failure or completion and must remain distinct until authoritative state or
evidence is recovered.

## State and memory

The platform uses distinct state for distinct purposes:

| State | Purpose | Authority |
| --- | --- | --- |
| Chat history | User-visible conversation | Chatbot database |
| Agent session JSON | Plans, step checkpoints, working context, task status | Session API |
| Platform task state | Admission, actor/subject ownership, idempotency, queue/run mapping | Task Gateway and Hatchet |
| LangGraph checkpoint | Explicit graph thread state | Checkpoint PostgreSQL |
| Semantic memory | Reusable, expiring project/session facts | Memory API |
| Project profile | Stable identity, paths, instruction files, validation method | Agent Framework source |
| Host effects | Actual files, containers, browser state, commands | Host and service-specific stores |

Semantic memory is supporting context. It is scoped, untrusted, and cannot
replace source inspection, profile identity, step checkpoints, or verification.

## Current boundaries

- Work is single-host and Docker-managed.
- Host filesystem and Docker operations are intentionally outside the chatbot
  process and pass through policy-controlled Ubuntu MCP.
- Browser state is process-owned; concurrent browser-session isolation remains
  an operational concern.
- Durable state does not provide exactly-once execution for arbitrary external
  effects. External-effect idempotency and stale-worker fencing remain important
  reliability controls.
- LangGraph is used only by explicit typed graphs. Ordinary `agent_v1` work uses
  Agent Framework step checkpoints rather than automatically becoming a graph.
- Public authorization, task identity binding, and high-privilege MCP policy
  remain security boundaries that must be hardened before wider exposure.

For component ownership and routing, continue with
[agent-task-routing.md](agent-task-routing.md). For operations and failure
analysis, use [tool-chain-logging.md](tool-chain-logging.md) and
[dependencies.md](dependencies.md).

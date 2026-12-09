# LangChain Subtool Proof-of-Concept Checklist

Status: **Superseded — historical checklist for a rejected target; unchecked
items are not an active implementation backlog**

Use this checklist with
[the architecture proposal](langchain-agent-framework-subtool.md). It is a
planning gate, not an implementation task list that authorizes deployment.

## Record the decision inputs

- [ ] First workflow and why the current Agent Framework runner is insufficient
- [ ] Expected runtime and concurrency
- [ ] Read-only versus mutating scope
- [ ] Required human interrupts and approval lifetime
- [ ] Data-residency and tracing constraints
- [ ] Checkpoint/event retention target
- [ ] Success metrics and comparison corpus
- [ ] Named owner for Agent Framework, subtool runtime, and database schemas

## Contract review

- [ ] Submit is idempotent and returns an existing job for a duplicate key
- [ ] Admission is durable before execution starts
- [ ] Status has explicit queued/running/waiting/completed/failed/cancelled states
- [ ] Event reads are cursor-based, bounded, and ordered
- [ ] Interrupt payloads and resume values have typed schemas
- [ ] Cancellation states whether external work remains in flight
- [ ] Result schema is framework-neutral and evidence-bearing
- [ ] Every control operation is authenticated and authorized
- [ ] Parent and child IDs are persisted before Agent Framework waits
- [ ] Parent restart reconciles by child ID instead of resubmitting

## Compatibility probes

- [ ] LiteLLM ordinary completion
- [ ] Local-model structured output
- [ ] Local-model tool call
- [ ] Remote-model tool call, if in scope
- [ ] Token streaming and usage metadata
- [ ] Browser MCP discovery, auth, invocation, and output conversion
- [ ] Safe Ubuntu MCP discovery, auth, invocation, and output conversion
- [ ] Model timeout, rate limit, refusal, and context overflow classification
- [ ] MCP disconnect and expired-session recovery
- [ ] Package versions and Python version pinned

## Persistence and recovery matrix

For each graph node, test the following and record expected replay behavior:

- [ ] Kill before node starts
- [ ] Kill during model call
- [ ] Kill during MCP call
- [ ] Kill after external effect but before node checkpoint
- [ ] Kill after node write but before super-step checkpoint
- [ ] Restart API only
- [ ] Restart worker only
- [ ] Restart PostgreSQL
- [ ] Restart Agent Framework only
- [ ] Restart both Agent Framework and subtool
- [ ] Host reboot
- [ ] Resume after an interrupt
- [ ] Cancel during every node type

Required outcome classifications:

- [ ] safely resumed
- [ ] safely retried by idempotency key
- [ ] waiting for user/operator decision
- [ ] failed with known no-effect outcome
- [ ] failed with ambiguous external outcome

## Security review

- [ ] Loopback-only deployment with no Traefik route
- [ ] No Docker socket or host root mount
- [ ] Workflow allowlist; no arbitrary imports or graph code
- [ ] MCP URL, model base URL, and system prompt not user-controlled
- [ ] Curated tool allowlist by workflow and node
- [ ] Separate service and database credentials
- [ ] Secrets absent from checkpoints, events, errors, and artifacts
- [ ] Prompt-injection tests against browser and memory content
- [ ] Input, output, event, artifact, and checkpoint size limits
- [ ] Per-parent and global concurrency/rate limits
- [ ] Dependency and container image scan
- [ ] Database checkpoint encryption decision recorded

## Operations review

- [ ] Liveness, readiness, and worker heartbeat are distinct
- [ ] Backup and restore tested with active and interrupted threads
- [ ] Schema migration forward and rollback rehearsed
- [ ] Checkpoint pruning and retention tested
- [ ] Resource limits and backpressure configured
- [ ] Parent/child/run/thread/checkpoint IDs correlate across logs
- [ ] Metrics cover queue, nodes, models, tools, interrupts, and storage growth
- [ ] Kill switch removes the subtool from Agent Framework tools
- [ ] Existing delegation path works while subtool is disabled
- [ ] Compose teardown preserves required data and leaves no orphan workers

## Comparative evaluation table

Fill one row per task for both engines.

| Task | Engine | Completed | Evaluator verdict | Duration | Model calls | Tool calls | Input/output tokens | Recovery test | Duplicate/ambiguous effects | Notes |
| --- | --- | --- | --- | ---: | ---: | ---: | --- | --- | --- | --- |
| | Agent Framework | | | | | | | | | |
| | LangGraph child | | | | | | | | | |

## Promotion gate

Promote beyond a canary only when all are true:

- [ ] A measured benefit exists in recovery, graph control, quality, latency, or cost
- [ ] No critical or high security finding remains open
- [ ] No accepted child run can be silently lost
- [ ] Duplicate submit and restart reconciliation pass
- [ ] Mutations, if any, have tested idempotency or ambiguity handling
- [ ] Human interrupt survives service restarts
- [ ] Parent evaluator rejects incomplete or unevidenced child output
- [ ] Backup, restore, rollback, and kill switch are rehearsed
- [ ] The owner accepts added service and dependency maintenance cost

If the only benefit is access to LangChain integrations, prefer a narrow adapter
or upstream contribution rather than retaining a second durable runtime.
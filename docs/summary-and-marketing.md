# Long Running AI Tools

## Project Overview, Architecture, and Marketing Narrative

**Tagline:** AI that works beyond the conversation.

**Supporting message:** Persistent projects. Multiple execution passes. Integrated verification.

**Repository:** https://github.com/videohead/long-running-ai-tools

**Purpose:** A single project-facing narrative covering the product proposition, major architectural components, persistent project model, agent harness, execution strategies, testing, demonstrations, and messaging.

## 1. Executive Summary

Long Running AI Tools is an open-source, self-hosted platform for initiating and coordinating AI-powered development and project work through a conversational interface. Its focus is not simply keeping one agent running longer. It is enabling **multiple execution passes against a persistent project**, organizing that work through **project taxonomy**, and connecting agent execution to durable workflows, tools, and an **integrated test suite**.

A project is the continuing unit of work. Individual agent runs and workflows are contributions to that project, not isolated conversations. Over successive passes, the system can support planning, implementation, testing, evaluation, and refinement while preserving the project's identity and work context.

The architecture combines Microsoft Agent Framework, LangGraph, Hatchet, LiteLLM, MCP services, and a Next.js chat interface. Its `core-services/test-utilities` component provides Docker-based service-pinned unit and integration test runners, supporting the larger goal of measurable, verifiable execution.

**Core story:** Move from one-off AI answers to structured, repeatable work on real projects, with continuity, visibility, and developer control.

## 2. The Problem: Real Projects Outlast Conversations

Chat interfaces make AI accessible, but project work is iterative. Requirements change, tasks depend on previous results, code must be tested, defects must be corrected, and new execution passes must build on earlier work.

A single long-running workflow is not the same as a long-lived project:

- **Conversation continuity** keeps an interaction coherent.
- **Agent-session continuity** preserves context for an agent.
- **Workflow durability** lets an execution survive interruption.
- **Project continuity** organizes multiple separate executions against the same evolving body of work.

The last distinction is central to Long Running AI Tools.

**From:** Ask an AI to perform a task and receive an output.

**To:** Establish a project, organize its work, execute multiple passes, verify results, and continue from accumulated progress.

## 3. Persistent Projects and Project Taxonomy

Project taxonomy is a foundational organizational capability, not a cosmetic label. It provides a way to associate requests, tasks, execution passes, and resulting work with a coherent project context.

The implemented mechanism today is the **project profile tag**: a request
containing `@audiobrain` (or an alias such as `AudioBrain`) resolves to a
stable, deterministic project profile with a canonical root, architecture,
runtime, and validation strategy, defined in
`agent-framework-service/project_profiles.py`. That profile anchors durable
requests, scoped context assembly, and memory retrieval. The deterministic
profile record is the authoritative project identity; probabilistic memory is
supporting reference context only. See
[project-context-memory.md](project-context-memory.md) and
[structured-task-cookbook.md](structured-task-cookbook.md).

Broader taxonomy — richer tag semantics, cross-pass grouping rules, and any
routing or permission effects — remains a capability identified by the project
owner. The exact schema, tag semantics, and enforcement rules beyond the
current profile resolution should be described from the implementation rather
than inferred here.

### Why taxonomy matters

- **Project identity:** Work can be associated with the same project over time.
- **Organization:** Related tasks and execution passes can be grouped.
- **Context:** Subsequent work can be informed by relevant project information.
- **Traceability:** Work can be understood in relation to its project and prior passes.
- **Reporting:** Project-level progress can be distinguished from individual task completion.
- **Routing opportunities:** Taxonomy may inform workflow or tool selection where the implementation supports it.

### Questions to document from the code

1. What constitutes a project, tag, and taxonomy term?
2. How are project identifiers assigned and validated?
3. Which tasks, runs, artifacts, and checkpoints carry project metadata?
4. How is project context selected on a later execution pass?
5. Does taxonomy affect permissions, routing, or only organization?
6. What is the authoritative project record?

Do not claim that taxonomy enforces isolation, authorization, or automatic context retrieval without implementation evidence.

## 4. Multiple Execution Passes on One Project

The platform's project-oriented model supports repeated execution against a single project. Each pass can focus on a bounded objective and contribute to an evolving result.

### Illustrative development cycle

| Pass | Focus | Evidence of progress |
|---|---|---|
| 1 | Inspect requirements and current state | Baseline assessment and identified gaps |
| 2 | Plan work | Prioritized tasks and acceptance criteria |
| 3 | Implement a bounded change | Code and artifact changes |
| 4 | Run tests | Test reports and failures |
| 5 | Repair and refine | Fixes linked to failures |
| 6 | Evaluate outcomes | Verified results and remaining issues |
| 7+ | Continue project development | Updated plan and subsequent deliverables |

This is an example, not a mandatory execution sequence. Passes may use different execution strategies, models, and tools.

### The essential continuity contract

For a later pass to be useful, it should be able to determine:

- Which project it belongs to.
- What objective this pass is intended to accomplish.
- What previous passes produced.
- Which decisions, constraints, and artifacts remain relevant.
- What is complete, incomplete, failed, or awaiting review.
- What verification evidence is available.
- What should happen next.

**Design principle:** A completed run is not necessarily a completed project.

## 5. Agent Harness: Making Model Intelligence Operational

An **agent harness** is the runtime scaffolding around a model that manages model and tool calls, context, memory, planning, execution, approvals, and results. A model may generate a convincing answer; the harness provides mechanisms for turning that capability into controlled, multi-step action.

Reliable harness design emphasizes:

1. Bounded tasks and explicit completion criteria.
2. State persisted outside temporary model context.
3. Relevant context selection instead of replaying all history.
4. Clear tool contracts and scoped permissions.
5. Objective verification of results.
6. Controlled retries, recovery, and escalation.
7. Structured handoffs between sessions.
8. Observability, cost limits, and human oversight.

### Microsoft Agent Framework harness

Microsoft Agent Framework documents a built-in harness composed from its agent and context-provider primitives. Documented features include function invocation, per-service-call history persistence, optional compaction, todo tracking, plan/execute modes, file memory, tool approvals, and OpenTelemetry observability. Defaults and optional features vary by language and configuration.

**Architecture guidance:** Use native MAF harness capabilities where appropriate rather than duplicating planning, memory, approval, or compaction mechanisms in surrounding services. Verify which features are actually configured in this project.

### Harness versus project continuity

An agent harness governs the behavior of an agent execution. Project taxonomy and persistent project records organize the broader lifecycle across many executions. These responsibilities complement one another, but should not be conflated.

## 6. Multiple Execution Models, One Platform

Not every task needs the same execution strategy. Long Running AI Tools integrates technologies with overlapping but distinct responsibilities.

### Microsoft Agent Framework (MAF)

Supports agent-oriented planning, tool use, context management, evaluation, and harness capabilities. Its agent loop is useful when the agent needs to make dynamic decisions about how to accomplish a bounded objective.

### LangGraph

LangGraph is a low-level orchestration framework and runtime for long-running, stateful agents. It models execution as graphs of shared state, nodes, and edges and supports:

- Explicit control flow and branching.
- Deterministic and model-driven steps in the same graph.
- Checkpoint-based persistence and resumption.
- Human-in-the-loop interrupts and state inspection.
- Short-term and longer-term memory patterns.
- Streaming of tokens, state updates, and execution events.

LangGraph is **not merely a checkpoint library** and should not be described as subordinate to MAF. It is a distinct execution option for tasks that benefit from explicit state transitions and workflow control.

### Hatchet

Hatchet supplies a self-hosted control plane and worker-oriented durable task infrastructure in this project. Its role should be distinguished from the internal agent loops of MAF and LangGraph.

### Execution strategy

| Pattern | Best suited to |
|---|---|
| Direct chat/tool execution | Short, bounded interactions |
| MAF agent/harness execution | Dynamic agent planning and tool use |
| LangGraph execution | Explicit stateful workflows, branches, pauses, and resumption |
| Hatchet-managed background execution | Scheduled or durable worker-backed tasks |
| Repeated project passes | Iterative development across separate executions |

These patterns can be combined, but each execution reflects clearly defined ownership of state, retries, completion, and approvals that may vary slightly by execution run.

## 7. Core Services and Responsibilities

The published repository overview describes independently deployable Docker Compose services on one host.

| Component | Role |
|---|---|
| `core-services/chatbot` | Authenticated Next.js chat UI, application tools, and MAF delegation |
| `core-services/agent-framework-service` | MAF planner, generator, evaluator, durable tasks, sessions, and memory APIs |
| `core-services/task-platform` | Authenticated Task Gateway, Hatchet worker, typed workflows, and LangGraph checkpoints |
| `core-services/hatchet-control` | Self-hosted Hatchet control plane and scoped token provisioning |
| `core-services/litellm` | OpenAI-compatible model routing, usage, and spend accounting |
| `core-services/ubuntu_mcp_server` | Policy-controlled filesystem, command, and Docker MCP tools |
| `core-services/browser-mcp` | Stateful browser automation MCP service |
| `core-services/filebrowser` | Human file management |
| **`core-services/test-utilities`** | **Docker-only, service-pinned unit and integration test runners** |
| `core-services/docs` and `core-services/scripts` | Cross-service documentation and integrated stack lifecycle commands |

Paths above reflect the owner's `core-services/` layout and the component names in the repository overview; confirm the exact checkout root before using them in scripts.

### State ownership is a design priority

Define authoritative ownership for:

- Project identity and taxonomy.
- Individual task/run lifecycle.
- MAF agent sessions, memory, and todos.
- LangGraph graph state and checkpoints.
- Hatchet job status and retries.
- Artifacts, test results, and approvals.

Durable execution, checkpointing, and project history are related, but not interchangeable.

## 8. Integrated Test Suite and Verification

**`core-services/test-utilities` is a first-class part of the platform.** The repository describes Docker-only, service-pinned unit and integration test runners. That makes testing part of the architecture rather than an afterthought, and each service does not require its own test environment.

### Two levels of testing

**Platform verification:** Test individual services and their integrations, including routing, API contracts, persistence, and tool connections as covered by the implemented suite.

**Agent-work verification:** Evaluate whether a specific execution pass actually achieved its objective and whether later passes correctly build on the result. This is a recommended broader validation model; do not assume every scenario is already automated in `test-utilities`.

### Why this matters for the product story

- A workflow completing is not proof that its output is correct.
- A passing unit test is not proof that an entire project objective is met.
- Multi-pass execution requires evidence that progress is cumulative rather than repetitive or regressive.
- Integrated tests make architecture claims demonstrable and help detect regressions as services evolve.

**Marketing statement:** Built to test the work, not just execute it.

### Recommended testing coverage to document or expand

| Area | Example acceptance test |
|---|---|
| Service integrity | Service-specific unit and integration tests pass in isolated Docker runners |
| Task routing | A structured request reaches the intended execution strategy |
| Taxonomy | Related passes are associated with the correct project |
| Multi-pass continuity | A later pass uses persisted project context and prior artifacts |
| MAF harness | Tool limits, approvals, memory, and planning behave as configured |
| LangGraph | Graph resumes from a checkpoint with expected state |
| Hatchet recovery | Interrupted work retries or resumes without unsafe duplication |
| Tool permissions | Unauthorized host or browser actions are rejected |
| Verification | Failed acceptance checks prevent unsupported completion claims |
| Cost and observability | Usage and failure traces are attributable to a run/project |

These are proposed acceptance criteria, not an inventory of tests verified as present.

## 9. Reliability, Recovery, and Developer Control

The platform's reliability story should rest on observable behavior, not on claims of unrestricted autonomy.

A sound operating model includes:

- **Task decomposition:** Keep work small enough to inspect and verify.
- **Externalized state:** Persist progress, decisions, artifacts, and unresolved issues.
- **Context management:** Load relevant project context, not an indiscriminate transcript.
- **Handoffs:** Leave a stable workspace and a clear next action.
- **Failure recovery:** Define timeouts, retry limits, idempotency, and escalation.
- **Human approval:** Require review for sensitive or consequential operations.
- **Resource controls:** Bound model calls, execution time, and cost.
- **Observability:** Track runs, errors, outputs, and test evidence.

### Example execution-pass handoff (illustrative)

```yaml
project_id: example-project
pass_id: pass-004
objective: Fix authentication regression
status: needs_review
completed:
  - Updated authentication validation
artifacts:
  - src/auth.py
verification:
  - suite: authentication_unit_tests
    result: passed
remaining:
  - Run integration tests with external identity service
next_action: Request test credentials and rerun integration suite
```

This illustrates the kind of structured continuity record worth documenting. It is not a claim that the repository uses this exact schema.

## 10. Primary Product Differentiators

### 1. Project-oriented rather than conversation-oriented

Work is associated with persistent projects through taxonomy and related metadata.

### 2. Multiple execution passes

Projects can be advanced through repeated, bounded cycles of analysis, implementation, testing, and refinement.

### 3. More than one execution strategy

MAF and LangGraph provide different approaches to agentic execution, while Hatchet supports durable background work.

### 4. Integrated tools and model flexibility

MCP connects execution to controlled development and browser environments. LiteLLM supports routing and usage accounting.

### 5. Integrated verification

`core-services/test-utilities` supports repeatable service-level testing, with a clear path toward broader project-pass validation.

### 6. Self-hosted control

The Docker-based stack is designed to run under developer control. External models or services may still have separate usage costs.

## 11. Marketing Narrative

### Recommended headline

# AI that works beyond the conversation.

### Recommended subheadline

**Persistent projects. Multiple execution passes. Integrated verification.**

### Main product copy

AI assistants are good at answering questions. Real projects require more.

Long Running AI Tools is an open-source, self-hosted platform for organizing AI work around persistent projects and carrying that work forward through multiple execution passes.

Project taxonomy provides the organizational foundation. Microsoft Agent Framework and LangGraph offer complementary agent and workflow execution approaches. Hatchet supports durable background tasks. MCP connects agents to development tools, while LiteLLM provides flexible model routing.

An integrated test suite supports the verification needed to turn AI activity into measurable engineering progress.

**One project. Multiple passes. Progress you can inspect and test.**

### Alternative developer headline

**An agent harness is the beginning, not the whole system.**

Long Running AI Tools connects harness capabilities to project taxonomy, stateful orchestration, durable task execution, tool access, and testing so AI work can extend beyond a single session or run.

### Alternative open-source headline

**Building practical infrastructure for project-oriented AI execution.**

A modular, self-hosted environment for experimenting with durable agents, explicit workflows, multi-pass development, and reproducible validation.

## 12. Suggested Website or README Structure

1. **Hero:** AI that works beyond the conversation.
2. **The problem:** Real projects outlast chats and individual agent runs.
3. **Persistent projects:** Taxonomy and project-level organization.
4. **Multiple passes:** Repeated work against one evolving project.
5. **Execution options:** MAF, LangGraph, and Hatchet, with clear boundaries.
6. **Tools and models:** MCP integrations and LiteLLM.
7. **Testing and evidence:** Integrated test suite and validated demonstrations.
8. **Developer control:** Self-hosting, permissions, observability, and approvals.
9. **Architecture:** Service map and responsibility boundaries.
10. **Get started:** Repository, installation, example workflow, and contribution links.

**Primary CTA:** Explore on GitHub.

**Secondary CTA:** See a multi-pass project demonstration.

## 13. Demonstrations That Prove the Story

The strongest case study is not merely an agent running for hours. It is a project progressing across multiple passes with traceable, verified results.

| Demonstration | What it should prove |
|---|---|
| One project, multiple passes | Successive runs share project identity and build on earlier artifacts |
| Taxonomy-based organization | Tasks and results can be located by project context |
| MAF agent execution | Harness-supported planning and tool use operate as configured |
| LangGraph stateful workflow | Explicit transitions, checkpoints, and pause/resume behavior work |
| Hatchet interruption recovery | Background execution handles failure without unsafe repetition |
| Integrated test suite | Service-level unit/integration checks execute reproducibly |
| Verification-driven refinement | Failed tests lead to a subsequent corrective pass |
| Human intervention | Approval or review can alter execution safely |
| Context efficiency | A new pass retrieves needed context without replaying all history |
| Operational accountability | Execution traces, outputs, duration, and usage can be inspected |

For each case study, record the original request, project identifier, pass identifiers, execution route, model, tools, duration, artifacts, tests, failures, recoveries, human intervention, and outcome.

## 14. Documentation and Engineering Priorities

1. **Document the taxonomy schema** and how project tags propagate through task and workflow records.
2. **Document the multi-pass lifecycle** with a concrete, real project example.
3. **Map execution routes** for direct chat, MAF, LangGraph, and Hatchet.
4. **Identify state ownership** and recovery contracts across all runtimes.
5. **Inventory `core-services/test-utilities`** with actual suites, commands, coverage, and CI behavior.
6. **Link execution results to verification evidence** wherever supported.
7. **Publish failure-injection and resume demonstrations** with reproducible outcomes.
8. **Make project-level progress visible** without equating run completion with project completion.
9. **Audit permissions, approvals, retries, and resource budgets** against implemented behavior.
10. **Use measured demonstrations to refine marketing claims.**

## 15. Final Positioning

**Long Running AI Tools**

**AI that works beyond the conversation.**

An open-source, self-hosted platform for persistent, project-oriented AI work. Organize tasks through project taxonomy, advance projects through multiple execution passes, choose between complementary agent and workflow execution strategies, and support results with integrated testing.

**Persistent projects. Multiple execution passes. Integrated verification.**

The project's most compelling contribution is not simply making AI run longer. It is building the infrastructure for **organized, iterative, inspectable, and testable AI work on projects that continue over time**.

## Sources and Further Reading

- [Long Running AI Tools repository](https://github.com/videohead/long-running-ai-tools) — published services and project documentation.
- [Effective Harnesses for Long-Running AI Agents, Creole Studios](https://www.creolestudios.com/anthropic-harness-design-for-reliable-ai-agents/) — harness design, continuity, verification, recovery, and handoffs.
- [Agent Harness, Microsoft Learn](https://learn.microsoft.com/en-us/agent-framework/concepts/harness) — native MAF harness architecture and capabilities.
- [LangGraph overview, LangChain documentation](https://docs.langchain.com/oss/python/langgraph/overview) — graph orchestration, persistence, interrupts, streaming, and memory.

*External concepts are summarized and adapted. Project-specific marketing language and recommendations are original synthesis.*

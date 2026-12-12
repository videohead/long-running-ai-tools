# Effective Harnesses for Long-Running AI Agents

> Reference only: this is an external-design summary, not a description of the
> deployed Core Services implementation. Use
> [`../../docs/long-running-project-work.md`](../../docs/long-running-project-work.md)
> and repository source for current behavior.

**Source:** [Creole Studios: Effective Harnesses for Long-Running AI Agents](https://www.creolestudios.com/anthropic-harness-design-for-reliable-ai-agents/)  
**Article updated:** July 29, 2026

## Executive summary

The article argues that **the reliability of an AI agent depends as much on its harness architecture as on the underlying language model**.

An *agent harness* is the software infrastructure surrounding an LLM that manages context, tools, memory, execution, permissions, verification, and recovery.

Long-running agents cannot rely on conversational context alone. They need persistent state, structured tasks, explicit handoffs, and mechanisms for validating completed work.

## 1. The six essential components

| Component | Purpose |
|---|---|
| **Task decomposition** | Break complex objectives into bounded, independently verifiable tasks. |
| **Persistent state** | Preserve progress, decisions, errors, and task status outside the LLM context. |
| **Context management** | Supply only information relevant to the current operation. |
| **Tool orchestration** | Control tool availability, execution, permissions, and results. |
| **Verification** | Validate actual outcomes rather than trusting the agent's claims. |
| **Failure recovery** | Support retries, alternative approaches, checkpoints, and escalation. |

These components collectively turn an LLM from a conversational system into a more dependable execution system.

## 2. Anthropic's approach to long-running agents

The article describes an architectural pattern that separates **initialization from execution**.

### Initialization agent

An initial agent:

1. Interprets the overall project specification.
2. Establishes the working environment.
3. Decomposes the project into manageable tasks.
4. Creates persistent progress-tracking artifacts.

### Execution agents

Subsequent agent sessions:

1. Read the current project state.
2. Review previous progress and decisions.
3. Select an incomplete task.
4. Execute the task.
5. Verify the results.
6. Update persistent state.
7. Leave a clear handoff for the next session.

**Key insight:** Continuity comes from durable external artifacts, not from keeping the entire conversation in the context window.

## 3. Context management is critical

The article challenges the assumption that larger context windows automatically produce more capable agents.

Loading everything into context introduces problems:

- Higher token consumption and costs.
- More irrelevant information.
- Greater difficulty identifying the immediate objective.
- Increased risk of losing important instructions among historical details.

Instead, the harness should assemble a focused working context containing:

- Current objective and active task.
- Relevant project files.
- Applicable constraints.
- Recent architectural decisions.
- Previous failures.
- Available tools.

This makes **context selection an architectural responsibility**, rather than something left entirely to the model.

## 4. Verification must be independent

Agents should not determine success merely by evaluating their own generated responses.

Completion should be established through observable evidence:

- Automated tests.
- API response validation.
- Schema checks.
- File-system inspection.
- Browser-based tests.
- Static analysis.
- Human approval where necessary.

This separates *the agent believes it succeeded* from *the system has verified success*.

## 5. Recovery and handoffs

Long-running execution inevitably encounters interruptions. The harness should preserve enough information to recover without reconstructing the entire execution history.

A useful handoff should preserve:

- What was completed.
- What remains unfinished.
- Which files changed.
- What tests passed or failed.
- Which decisions were made.
- What the next agent should do.

The system should also distinguish between errors that can be retried automatically and failures requiring human intervention.

---

# Assessment: Relevance to MAF and LangGraph architecture

The following section is an architectural interpretation of the article, not a claim that the article specifically evaluates Microsoft Agent Framework (MAF), LangGraph, Metis Router, or MCP.

## 1. The harness should own execution state

Neither the LLM nor the conversation history should be the authoritative record of workflow progress.

Separate:

- **Agent reasoning:** Deciding what to do.
- **Workflow state:** Recording what has happened.
- **Execution infrastructure:** Performing operations.
- **Verification:** Establishing whether operations succeeded.

## 2. Context should be assembled dynamically

A well-designed harness should allow precise control over:

- Which MCP tools are exposed.
- Which project resources enter context.
- Which previous decisions remain relevant.
- How much execution history is retained.
- What information persists between sessions.

This is especially relevant when evaluating frameworks for explicit context boundaries and tool access.

## 3. Agent execution should be resumable

Rather than treating a multi-hour workflow as one continuous conversation, support independent execution segments.

Each segment should have:

- A defined objective.
- A known starting state.
- Explicit success criteria.
- A durable checkpoint.
- A recoverable failure state.

## 4. Verification should be part of orchestration

For MAF versus LangGraph testing, evaluate more than whether an agent produces an answer.

| Measurement | What it establishes |
|---|---|
| Task completion accuracy | Whether requested work was actually completed. |
| Context efficiency | How much context was required. |
| Recovery success | Whether interrupted workflows resume correctly. |
| Tool execution reliability | Whether MCP operations behave predictably. |
| State consistency | Whether persisted progress matches reality. |
| Verification accuracy | Whether the system correctly identifies success and failure. |

These are recommended evaluation dimensions, not a benchmark supplied by the article.

## Bottom line

**Agent reliability is primarily a systems-engineering problem, not simply a model-selection problem.**

Three design requirements follow:

1. **Persistent state must exist independently of the model.**
2. **Context must be deliberately selected and constrained.**
3. **Every meaningful operation must have verifiable completion criteria.**

The article is useful as an architectural overview, although it does not provide a detailed implementation specification for Microsoft Agent Framework or LangGraph.

**Recommendation:** Use these principles as the basis for a MAF/LangGraph evaluation. The most meaningful comparison is not which framework produces the most sophisticated agent behavior, but **which allows reliable, observable, resumable execution with the least unnecessary complexity**.

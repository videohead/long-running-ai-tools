---
name: "Core Services Architecture Assessment"
description: "Use when reviewing, comparing, redesigning, or planning the /opt/core-services architecture. Enforces current-state evidence, risk scoring, alternatives, and comparable outputs across planning agents."
---
# Architecture assessment instructions

Use [the architecture baseline](../architecture-summary.md) as orientation, then
verify material claims against manifests and implementation. The baseline can be
wrong or stale; identify conflicts instead of repeating them.

## Review stance

- Review the system that exists before proposing a target architecture.
- Separate facts, inferences, assumptions, and recommendations.
- Prefer compose manifests, lifecycle scripts, routes, clients, and entrypoints
  over prose documentation when sources conflict.
- Separate intended configuration from observed runtime behavior.
- Evaluate this as a single-host Docker platform unless the task explicitly
  supplies multi-host or multi-tenant requirements.
- Keep the product intent explicit: long-running chat sessions are durable
  workspaces for implementing and validating real project changes, not merely
  conversational front ends.
- Preserve working capabilities unless a recommendation explicitly replaces
  them and explains the migration.
- Do not recommend Kubernetes, queues, service meshes, or new databases merely
  because they are conventional. Tie every new component to a demonstrated
  requirement, failure mode, or scaling threshold.
- Treat the Ubuntu MCP host root and Docker socket path as host-equivalent
  privilege. Treat loopback as network placement, not authorization.
- Treat HTTP success and model narration as insufficient evidence of completed
  host work.

## Required analysis

1. Map components, ownership, protocols, state stores, trust boundaries, and
   deployment ownership.
2. Trace ordinary chat, delegated work, model inference, host mutation,
   authentication, session persistence, and semantic memory paths. Include
   planner, generator, and evaluator boundaries, checkpoint frequency, and
   which stage is permitted to mutate external state.
   Include the evidence used to decide that a project task is verified,
   partial, failed, or safe to continue.
3. Identify single points of failure, shared blast radii, hidden coupling,
   duplicated responsibilities, and stale documentation.
4. Assess authentication, authorization, least privilege, secrets, tenant and
   session isolation, auditability, and supply-chain risk.
5. Assess timeout, cancellation, retry, idempotency, checkpoint, restart,
   partial-side-effect, and rollback semantics.
6. Assess deployment versioning, health/readiness, logs/traces/metrics, backup
   and restore, schema migration, capacity, and cost controls.
7. Compare at least three options:
   - harden the current architecture;
   - simplify or consolidate selected boundaries;
   - a larger redesign justified by explicit future requirements.
8. Score all ten dimensions in the baseline rubric from 1 to 5 with evidence.

## Required output contract

Return these sections in this order so assessments from different models can be
compared mechanically:

1. **Executive verdict**: no more than 200 words.
2. **Architecture model**: component and request-flow summary; include one Mermaid diagram.
3. **Verified facts**: table with claim, evidence file, and confidence.
4. **Contradictions and unknowns**: stale docs, unresolved runtime facts, and assumptions.
5. **Findings**: severity-ordered table with ID, severity, affected boundary,
   evidence, consequence, and recommendation.
6. **Scorecard**: all ten rubric dimensions, numeric score, evidence, and rationale.
7. **Options**: current-state hardening, selective simplification, and strategic redesign.
8. **Recommendation**: selected option, why it wins, and what would change the decision.
9. **Roadmap**: now, next, later; each item must have acceptance criteria and dependencies.
10. **Validation plan**: tests, probes, failure injection, migration rehearsal, and rollback checks.
11. **Questions for the owner**: only questions whose answers could change the recommendation.

## Finding severity

- `Critical`: credible path to host compromise, secret compromise, unrecoverable
  data loss, or uncontrolled public mutation.
- `High`: likely security boundary failure, durable execution corruption,
  systemic outage, or recovery failure.
- `Medium`: material operability, coupling, isolation, performance, or migration risk.
- `Low`: bounded maintainability or documentation weakness.

## Recommendation quality bar

Each recommendation must include:

- the concrete problem and evidence;
- the proposed boundary or contract change;
- migration and rollback approach;
- security and failure-mode effects;
- operational cost and new dependencies;
- measurable acceptance criteria;
- trigger conditions if deferred.

Avoid generic recommendations such as "add monitoring," "use zero trust," or
"adopt microservices." Name the signal, enforcement point, owner, and proof.
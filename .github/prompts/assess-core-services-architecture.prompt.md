---
name: "Assess Core Services Architecture"
description: "Produce a standardized, evidence-grounded architecture assessment of /opt/core-services for comparison with other planning agents."
argument-hint: "Optional priorities or future requirements to evaluate"
agent: "plan"
---
# Assess the core-services architecture

Perform an independent architecture assessment of `/opt/core-services`.

Read and follow:

- [Architecture baseline](../architecture-summary.md)
- [Assessment instructions](../instructions/architecture-assessment.instructions.md)

Treat the baseline as a hypothesis, not authority. Verify important claims
against repository source, especially Compose manifests, `scripts/stack`, API
routes, service clients, persistence adapters, MCP policies, and deployment
entrypoints. Report contradictions and unknown runtime facts explicitly.

Evaluate how well the architecture supports its primary intent: long-running
chat sessions that implement and validate real project work across interrupted
model, process, and connection boundaries. Assess evidence of completion,
partial-side-effect recovery, and safe continuation, not just chat availability.

Additional priorities or future requirements supplied by the user:

`${input:priorities:None supplied. Evaluate the current single-host deployment and identify the thresholds that would justify a larger redesign.}`

Use the exact required output contract from the assessment instructions. Score
all ten rubric dimensions. Compare these three option classes:

1. Harden the current architecture with minimal structural change.
2. Simplify or consolidate selected services and contracts.
3. Adopt a larger target architecture only where explicit requirements justify it.

Finish with a recommendation, phased roadmap, acceptance criteria, migration
risks, and the smallest set of owner questions that could change the decision.
Do not modify application source or deployment state during the assessment.
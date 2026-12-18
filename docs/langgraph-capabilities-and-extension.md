# LangGraph capabilities and extension guide

**Audience:** developers planning new projects that need web search/scrape
pipelines (for example web-grounded RAG or a STAIR-style multi-stage
retrieval workflow) and want to know what LangGraph support exists today, how
Agent Framework delegates to it, and what building a new graph requires.

**Verified against deployed code on 2026-12-13.** Where this document and the
implementation disagree, the implementation wins.

## 1. Where LangGraph lives

LangGraph is **not** part of Agent Framework (AF). It runs only inside the
Task Platform worker:

- **Agent Framework (`agent_v1`)** uses the MAF three-stage pipeline
  (planner / generator / evaluator) with MAF step checkpoints. Its planner and
  evaluator are tool-free; the generator executes one checkpointed plan step at
  a time. `agent_v1` never runs "through LangGraph" by itself.
- **LangGraph (`langgraph_v1`)** is an explicit, allowlisted child workflow.
  Graphs are code: typed state, nodes, and a registry entry. Arbitrary graph
  code submitted at runtime is rejected by contract.

The delegation path from a chat task:

```mermaid
flowchart LR
    A[AF generator agent_v1] -->|langgraph_submit tool| G[Task Gateway POST /v1/tasks]
    G -->|journal + lease| H[Hatchet run state]
    H --> W[Task Platform worker]
    W -->|GRAPH_REGISTRY lookup| E[Graph engine]
    E --> C[(PostgreSQL checkpoints)]
    E -->|bounded JSON evidence| A
```

Relevant files:

| Piece | Location |
|---|---|
| `langgraph_submit` tool (allowlist, lineage, poll/cancel) | `agent-framework-service/app.py` |
| Gateway client `submit_langgraph` | `agent-framework-service/platform_tasks.py` |
| Workflow contract (`GraphName`, `SmokeTaskInput`) | `task-platform/task_platform/contracts.py` |
| Graph registry | `task-platform/task_platform/engines/langgraph.py` |
| Engine template to copy | `task-platform/task_platform/engines/retrieval_answer.py` |

## 2. Graphs available today

`GRAPH_REGISTRY` contains exactly two graphs:

### `normalize_text`

Smoke/checkpoint verification graph. Single `normalize` node, no model calls.
Useful only for verifying the pipeline, not for real work.

### `retrieval_answer` (scoped memory RAG)

A real bounded, checkpointed evidence-collection graph:

```mermaid
flowchart LR
    S([START]) --> R[retrieve]
    R --> RR[rerank / dedupe]
    RR --> AS[assess sufficiency]
    AS -->|gaps and rounds remain| R
    AS -->|sufficient or max rounds| F([END])
```

Characteristics that matter for resource planning:

- At most **3 retrieval rounds** (`retrieval_max_rounds`, bounded 1–3 by the
  contract), each querying the local memory service only
  (`MEMORY_SERVICE_URL`, default `http://127.0.0.1:8003`).
- **No LLM calls in the graph.** Retrieval, rerank, and sufficiency assessment
  are pure code. The parent AF agent synthesizes the final answer.
- Returns an evidence package (`retrieval_evidence`), the queries tried, the
  round count, `evidence_sufficient`, and `evidence_gaps`. When
  `evidence_sufficient` is false the parent agent is expected to preserve that
  uncertainty rather than paper over it.
- Every node transition is checkpointed under the PostgreSQL `AsyncPostgresSaver`
  thread keyed by `request_id`, so the run is durable and resumable.

## 3. What does not exist

Verified by exhaustive search of `core-services` on 2026-12-13:

- **No web search integration.** Zero hits for `web_search`, `brave`, `tavily`,
  `serper`, `searx`, or any search-provider wiring.
- **No web scraping.** Zero hits for `scrape` or `crawl` in service code.
- **No STAIR implementation.** The workflow is specified in §5 but nothing
  named STAIR exists in code, registries, or engine modules. It would be built
  from scratch against the §6 checklist.
- **No generic web-RAG graph.** `retrieval_answer` is memory-scoped only; it
  cannot reach the open web in any form.

So web-grounded RAG and STAIR are **feature gaps**, not wiring gaps: the
delegation machinery works, but there is nothing on the far side to delegate
to yet.

## 5. STAIR: target design

**STAIR (Structure Aware Information Retriever)** is a hierarchical,
structure-aware retrieval system. Orchestrated as a LangGraph graph, it
enables multi-hop, low-hallucination RAG workflows: instead of flat
top-k chunk retrieval, documents are traversed through their structural
hierarchy (document → section → subsection), each hop is scored against the
query before descending, and every returned evidence item carries full
provenance (source URI + section path) so the parent agent's synthesis stays
grounded.

Proposed graph shape, following the `retrieval_answer` engine contract:

```mermaid
flowchart LR
    S([START]) --> D[decompose]
    D --> P[structure-parse fetched docs]
    P --> R[retrieve per hop]
    R --> H{hop assess}
    H -->|coverage gaps, hops remain| R
    H -->|sufficient or budget exhausted| E[evidence-pack with provenance]
    E --> F([END])
```

Stage responsibilities (all pure code unless noted):

| Node | Role | Anti-hallucination property |
|---|---|---|
| `decompose` | Split the query into bounded sub-queries. Parent AF agent may pass structured sub-queries in the request; in-graph decomposition stays deterministic (no LLM calls) | Keeps the graph token-free like `retrieval_answer` |
| `structure-parse` | Parse fetched documents into a section hierarchy with paths and offsets | Every evidence item can cite an exact section path, not a fuzzy chunk |
| `retrieve` | Structure-aware hop: score sections at the current level, descend only into promising branches | Hierarchy traversal suppresses shallow top-k noise |
| `hop assess` | Coverage check: are sub-query intents satisfied with independent sources? Emits `gaps` like `retrieval_answer` | Insufficient evidence is reported, not padded |
| `evidence-pack` | Rank, dedupe, attach `source_uri` + section path + revision to each item; set `evidence_sufficient` | Parent synthesizes only from provenance-carrying evidence |

Budget constraints imposed by the delegation path (§4):

- **Hard ceiling:** the whole graph must finish well under the parent's 300 s
  `langgraph_submit` timeout. Suggested internal budget: per-fetch timeout
  ~10 s, total fetch budget ~120 s, max 3 hops (`max_hops` bounded 1–3 like
  `retrieval_max_rounds`).
- **Fetch bounds:** cap concurrent fetches and total documents per run;
  robots/allowlist policy belongs in the scrape provider client, not nodes.
- **No LLM calls in-graph.** Synthesis stays with the AF parent; the graph's
  job is retrieval quality and provenance, which is also what keeps STAIR
  cheap in tokens.

External dependency: STAIR needs the web search/scrape layer that does not
exist yet (§3) — a provider decision (hosted API key vs self-hosted like
searxng) is the first blocker before implementation.

### Reference implementation: Auto-STAIR (Apache 2.0)

An external reference exists: **Auto-STAIR** (GitHub `Varun-Esarapu/Auto-STAIR`,
HF Space `varun-e/Auto-STAIR`, paper arXiv:2609.03874) is a zero-shot
implementation of IBM Research's STAIR, already orchestrated in LangGraph.
Its graph is structurally close to the proposal above:

```mermaid
flowchart LR
    S([START]) --> R[route_leaf: Table-2 ToC prompt -> LeafTrie snap]
    R --> FG[fetch_and_grade: intact leaf text + sufficiency grade]
    FG -->|insufficient, hop 2| R
    FG -->|sufficient or 2 hops done| SY[synthesize_answer with citations]
    SY --> F([END])
```

Components worth reusing (the core algorithm is small and dependency-light):

| Component | What it does | Portability to Task Platform |
|---|---|---|
| `ToCParser` / `DynamicToCInducer` | Native PDF outline parsing (PyMuPDF), font-cluster heading induction for unindexed PDFs, docx/md/txt support | Direct port; induction LLM call should route via LiteLLM, not Groq |
| `LeafTrie` | 4-tier validation (exact → prefix → fuzzy → snap) that constrains every router output to the document's valid leaf set; this is the 0% structural-hallucination guarantee | Direct port; pure stdlib (`difflib`) + pydantic |
| LangGraph `STAIRState` graph | `route_leaf → fetch_and_grade → (loop ≤ 2 hops) → synthesize_answer` with conditional edges | Same shape as §5; add `AsyncPostgresSaver` checkpointer and timeline spans |

Key differences that must change when adopting it as a Task Platform graph:

1. **In-graph LLM calls.** Auto-STAIR calls Groq inside `route_leaf`
   (router), `fetch_and_grade` (sufficiency), and `synthesize_answer`
   (synthesis). The platform convention (and §5) keeps synthesis with the AF
   parent; routing and grading may legitimately need small model calls, which
   should go through LiteLLM and count against the graph's bounded budget.
   A token-free variant is possible by replacing the LLM router with the
   BM25/lexical-overlap fallback that the repo already contains.
2. **No checkpointing.** Auto-STAIR compiles the graph without a
   checkpointer and holds pydantic objects (`ToCTree`, `LeafStore`) in state —
   not serializable for `LANGGRAPH_STRICT_MSGPACK=true`. State must carry
   JSON-safe values (leaf titles, paths, IDs) with documents resolved from a
   store by ID per node.
3. **No durability or lineage.** No `request_id` thread key, no Hatchet
   integration, no parent-task lineage; the §6 checklist applies in full.
4. **Document-shaped, not web-shaped.** Auto-STAIR retrieves within one
   pre-ingested document. For the web RAG use case, ingestion becomes:
   scrape page → derive section structure (HTML headings map naturally onto
   `ToCNode`) → build `ToC_D` → same retrieval loop.

## 6. Building a new graph (checklist)

## 4. How AF resource consumption behaves during delegation

The delegation design is already resource-conscious, with one timing caveat:

- **Token cost stays with the parent only.** The graph performs no model calls,
  so retrieval rounds do not consume tokens. The parent generator pays tokens
  once, to read the returned evidence and synthesize.
- **Input and output are bounded.** `langgraph_submit` caps `input_text` at
  4,096 characters and truncates returned evidence JSON to 12,000 characters.
- **Child tasks are durable and cancellable.** The child runs under Hatchet;
  the parent tool polls the gateway every 1 second and cancels the child if the
  parent run is cancelled or a 300-second timeout fires.
- **Caveat: wall-clock, not tokens.** While `langgraph_submit` polls, it
  occupies a generator iteration and blocks up to 300 s. A new web-scraping
  graph must therefore keep its own internal time bounds (per-fetch timeout,
  total budget) well under 300 s, or the parent will burn generator time and
  iterations even though it burns no tokens on the graph itself.

## 5. Building a new graph (checklist)

A new project graph requires changes across the platform, by design:

1. **Contract:** add the graph name to `GraphName` (`contracts.py`) and any
   new bounded input fields to `SmokeTaskInput` (with `Field` bounds; the
   validator enforces required lineage).
2. **Engine:** create a new module under `task-platform/task_platform/engines/`
   following `retrieval_answer.py`: `TypedDict` state, node functions,
   conditional edges, `AsyncPostgresSaver` checkpointing keyed by
   `request_id`, `TimelineRecorder` spans, and bounded output fields on
   `SmokeTaskOutput`. Keep model calls out of the graph; return evidence for
   the parent agent to synthesize.
3. **Registry:** add a `GraphDefinition` entry to `GRAPH_REGISTRY` in
   `engines/langgraph.py`.
4. **Tool surface:** update the `langgraph_submit` docstring in
   `agent-framework-service/app.py` so the generator knows when to pick the
   graph, and update `pipeline.py`'s generator rules only if new selection
   guidance is needed.
5. **Tests:** extend `task-platform/tests/test_engines.py` and the gateway
   tests; add a live case to the `langgraph-e2e` canary in `test-utilities/run`.
6. **Docs:** add a request/response example to
   [structured-task-cookbook.md](structured-task-cookbook.md) and update the
   graph list in the tool docstring.
7. **Deploy:** rebuild the Task Platform image (`task-platform/scripts/control
   build && ... start`) and re-run `./test-utilities/run langgraph-e2e`.

### Suggested shape for the web RAG graph

- **Web RAG graph** (e.g. `web_rag`): `search -> fetch/scrape -> chunk+rank ->
  assess` with a bounded round count and a hard total fetch budget. Shares the
  search/scrape provider dependency with STAIR (§5); STAIR is effectively the
  structure-aware upgrade of the same pipeline, so building the provider client
  once serves both. Optionally write distilled evidence back to the memory
  service so future `retrieval_answer` rounds can reuse it.

## Related docs

- [agent-task-routing.md](agent-task-routing.md) — the LangGraph boundary and routing rules
- [structured-task-cookbook.md](structured-task-cookbook.md) — request JSON examples and the graph authoring checklist
- [timeouts-and-timers.md](timeouts-and-timers.md) — where 1 s polling, 300 s delegation timeout, and engine budgets sit in the full timeout map
- [pipeline-stages.md](pipeline-stages.md) — planner/generator/evaluator budgets that the delegation caveat interacts with
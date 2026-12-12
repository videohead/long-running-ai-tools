# Project context and memory

This is supporting state for long-running project sessions. Project profiles
identify the work; task JSONB records authoritative progress; semantic memory
supplies bounded reusable facts and cannot establish that a project change is
complete.

This document defines how the agent platform identifies projects, carries authoritative task context, retrieves semantic memory, and removes stale data.

## Context layers

| Layer | Source of truth | Purpose | Freshness policy |
| --- | --- | --- | --- |
| Project profile | `agent-framework-service/project_profiles.py` | Stable project ID, aliases, canonical root, architecture, runtime, instructions, start and validation strategy | Updated in source and deployed with the harness |
| Task checkpoint | `TaskState` in `agent_sessions.state` JSONB | Plan, step results, working context, resolved profiles, memory retrieval events, verdict | Authoritative for one durable task |
| Semantic memory | `agent_memories` in pgvector | Reusable project/user/session/task facts and verified summaries | Scope, age, TTL, revision, confidence, supersession, purge |
| Raw evidence | Service logs, task traces, files, screenshots | Full command/tool evidence and artifacts | Retained by the owning service; referenced rather than embedded wholesale |

Project profiles are deterministic. Memory is probabilistic, bounded reference context and must not decide a project's identity, filesystem root, or build strategy. A request containing `@audiobrain`, the alias `AudioBrain`, or `/opt/dev-projects/audiobrain` resolves the stable profile ID `audiobrain` and root `/opt/dev-projects/audiobrain` before planning.

## Using project taxonomy

Use the stable tag in a durable request when you want the profile to be
unambiguous:

```text
/durable Audit @audiobrain documentation and validate the production build.
/durable Fix the current @videobrain help route and verify its public URL.
```

Aliases and canonical paths still work, so `AudioBrain` and
`/opt/dev-projects/audiobrain` resolve the same profile. Resolution happens
before planning. The planner and generator receive the profile&apos;s root,
architecture, runtime type, Docker strategy, validation command, public URL,
instruction files, and operational notes.

Inspect deployed tags and complete profile data with:

```bash
/opt/core-services/scripts/stack projects | jq
curl -fsS http://127.0.0.1:8000/project-profiles | jq
```

## Adding or changing a profile

Add a `ProjectProfile` in `project_profiles.py` with:

- stable lowercase `project_id` and human aliases;
- canonical host-facing `/opt/...` root;
- architecture and runtime shape;
- toolchain strategy (`docker-compose-build`, `docker-exec`, etc.);
- authoritative start and validation commands;
- instruction files that must be read first;
- short operational notes.

Do not put rapidly changing implementation details in the profile. Store those as revision-tagged or expiring memory, or derive them from current source. Add a resolution test and rebuild `agent-framework`, because source is baked into the image.

Resolved profiles are persisted in `TaskState.project_profiles`, exposed by the task status API and `GET /project-profiles`, injected into planner/generator prompts as authoritative context, and logged with the task. Project semantic memories use the stable profile ID as `scope_id`; canonical paths remain tool arguments.

## Memory retrieval and writes

Durable tasks query memory before planning and before every plan step. Filters include authenticated `subject_id`, stable project ID, canonical project path, chat session, inner task session, memory types, maximum age, and minimum similarity. Selected records are labeled untrusted and include provenance.

When no current source revision is supplied, revision-tagged memories are excluded. Revisionless memories are eligible only inside `TASK_MEMORY_MAX_AGE_DAYS` (30 by default). Automatic task summaries are written only after evaluator `PASS`, deduplicated by content hash, and expire after `TASK_MEMORY_TTL_DAYS` (14 by default).

| Setting | Default | Meaning |
| --- | --- | --- |
| `TASK_MEMORY_LIMIT` | `6` | Maximum records injected per retrieval phase |
| `TASK_MEMORY_MAX_AGE_DAYS` | `30` | Age ceiling for eligible records |
| `TASK_MEMORY_TTL_DAYS` | `14` | TTL for automatic verified task summaries |
| `TASK_MEMORY_MIN_SIMILARITY` | `0.35` | Vector similarity floor |

## Inspect and purge

Use the stack helpers:

```bash
/opt/core-services/scripts/stack projects
/opt/core-services/scripts/stack memory-list USER_ID audiobrain
/opt/core-services/scripts/stack memory-purge USER_ID audiobrain 30
# Review matches, then explicitly apply:
/opt/core-services/scripts/stack memory-purge USER_ID audiobrain 30 apply
```

The purge command defaults to dry-run and returns IDs, provenance, expiration, and content previews. The API also supports `expired_only`, `superseded_only`, and `source_revision`. Empty filters are rejected; matches over 1,000 records must be narrowed.

## Traceability

Every durable task persists and exposes:

- outer `chat_id` and correlation `run_id`;
- Task Gateway `platform_task_id`;
- deterministic inner MAF `session_id` and MAF `task_id`;
- resolved `project_profiles` and canonical `project_scopes`;
- `working_context` and step results;
- `memory_events` with phase, query ID, selected memory IDs, duration, and error;
- final evaluator verdict and completion-memory write event.

The memory service logs `memory.query`, `memory.store`, and `memory.purge`; the harness logs `task.memory_query_complete`, `task.memory_retrieved`, `task.memory_retrieval_error`, and completion-memory events. Use:

```bash
/opt/core-services/scripts/stack trace RUN_ID
```

See [tool-chain-logging.md](tool-chain-logging.md) for the complete hop-by-hop procedure.

## Tool paths and failures

MCP callers always use host-facing `/opt/...` paths. Ubuntu MCP maps those to `/host/opt/...` internally but normalizes returned paths back to `/opt/...`. `execute_command` runs one executable directly, not a shell: no pipes, redirections, semicolons, `&&`, substitutions, or globs. Pass `working_dir` explicitly.

Tool failures are structured results with `error`, `error_type`, `message`, `retryable`, and `suggestion`. Nonzero command exits are failures. The generator must correct and retry once; an unrecovered final tool failure marks the plan step failed rather than completed.

For Node projects, consult the profile and project instructions. Use `docker exec` only when the runtime container has development tools. For a production-only runtime such as AudioBrain's nginx image, use the documented Compose/start build so the Node build stage performs validation.

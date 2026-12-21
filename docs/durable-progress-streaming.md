# Durable Progress Streaming

This is the architecture note for a recurring complaint: **normal chat feels
alive, but once a request is handed to the durable execution path the interface
goes quiet — minutes, sometimes an hour or more, with almost nothing on screen.
Users read that silence as "it stopped" or "it's asleep."**

Read this before changing anything in the chatbot's delegation/progress path
(`lib/ai/tools/delegate-agent-framework.ts`, `app/(chat)/api/chat/route.ts`,
`components/chat/message.tsx`, `hooks/use-active-chat.tsx`, `lib/types.ts`) or
before touching harness progress endpoints. It explains *why* the symptom
persists across fixes, and lists the **open architectural decisions** that have
to be made explicitly rather than patched around one poll at a time.

## The two progress channels, in one sentence each

### Tool failure reporting (2026-12-20)

The durable task runner publishes the first failed tool result from its
`after_tool_call` hook, before the generator finishes its step. It recognizes
MCP text-content lists as well as plain JSON results, records the tool name and
bounded error detail in task history and narration, and checkpoints immediately.
The existing chatbot failure card surfaces the event on the next successful
progress poll (normally about 5 seconds after the tool returns). Reporting does
not wait for another model response or terminate a recoverable step: users can
see the failure while the harness attempts a correction and decide to intervene.

The absolute step deadline also applies when the activity watchdog is enabled.
Repeated tool calls cannot reset that deadline. This fixes a branch that skipped
the wall-time limit whenever the watchdog was active. A hung tool still requires
its own timeout; immediate reporting applies once an error result is available.

- **Normal chat mode:** the model emits a continuous `text-delta` token stream
  (plus reasoning tokens). It is verbose, incremental, and self-evidently live —
  the user watches the answer form. This is the "lots of revelations into how
  the model is processing the request" the platform already does well.
- **Durable handoff:** the model stops producing text. The chatbot calls
  `delegateToAgentFramework`, which submits work to the harness and then, from
  the **server**, polls the harness on a fixed interval
  (`PROGRESS_POLL_INTERVAL_MS` 6s for runs, `TASK_POLL_INTERVAL_MS` 5s for
  tasks). The only thing the browser ever sees is the occasional
  `data-waiting-status` part that each poll optionally writes.

The core problem is an **inversion**: the work that runs longest and matters
most produces the least frequent, least granular feedback. Token-level liveness
disappears the moment the request becomes the kind of request the platform is
actually built for.

## Why the silence is structural, not a tuning bug

Five facts, each verified in the current code. Each one independently removes
feedback; together they explain why "make it update more often" has never fixed
the feeling.

### 1. All progress rides one transient, global slot

> **Status 2026-12-12: partially fixed.** Delegation progress is now keyed by
> tool-call id (`WaitingStatusData.delegationId`), stored in a per-chat
> `delegationStatuses` map in `data-stream-provider.tsx` instead of one shared
> slot, and rendered as one card per running delegation. The plain-chat waiting
> line still uses the single `waitingStatus` slot (correct: one turn, one line).
> The `transient: true` persistence gap below is **not** yet fixed — that needs
> D1's independent channel. The text below describes the original state.

Progress is written as a single custom data part, `data-waiting-status`, with
`transient: true`
([lib/ai/tools/delegate-agent-framework.ts](../chatbot/lib/ai/tools/delegate-agent-framework.ts)).
On the client, `onData` funnels it into **one** React state slot via
`setWaitingStatus`
([hooks/use-active-chat.tsx](../chatbot/hooks/use-active-chat.tsx)), and the
delegation card reads that one global value
([components/chat/message.tsx](../chatbot/components/chat/message.tsx)).

Consequences:

- `transient: true` means the part is **never persisted**. It exists only while
  the HTTP response is open *and* the tab is attached. On refresh, navigate, or
  stream close it is gone, with no server-side trace of "what was last shown."
- **Last write wins.** The shape carries no task/execution/toolCall identity, so
  when several agents are delegated at once (the "multiple agents running at the
  same time" case) they do not get separate live cards — they overwrite a single
  shared line. To the user, N concurrent agents look like one line that changes
  rarely.

### 2. Progress is coupled to the life of one POST response

There is **no independent progress channel**. The harness progress endpoints —
`GET /runs/{id}/progress`, `GET /tasks/session/{id}`,
`GET /platform/tasks/{id}` — are fetched **only from inside the tool's `execute`
function on the server**. Nothing in the browser subscribes to them. Every byte
of durable feedback travels back down the single `/api/chat` response stream
that started when the user pressed send.

So the progress view has exactly the same lifetime as that one HTTP response.
When that response ends, the live view ends — regardless of whether the task is
still running on the server.

### 3. The route kills the stream long before the task finishes

> **Status 2026-12-12: addressed for the `/durable` path by D3.** Explicit
> durable requests now return promptly (fire-and-reply) and live in the D1
> channel, so the 31-minute teardown no longer strands them. Model-initiated
> delegations still hold the turn; the D1 card covers them across stream death.
> The text below describes the original state.

[app/(chat)/api/chat/route.ts](../chatbot/app/(chat)/api/chat/route.ts) sets:

```ts
export const maxDuration = 1860; // 31 minutes
```

But [lib/ai/tools/delegate-agent-framework.ts](../chatbot/lib/ai/tools/delegate-agent-framework.ts)
polls as if the budget were:

```ts
const TASK_MAX_WAIT_MS = 24 * 60 * 60 * 1000; // 24 hours
```

These two numbers describe different contracts, and the smaller one wins. For
any durable task that genuinely runs for "hours" — the case the user is
complaining about — the Next.js route function is torn down at ~31 minutes while
the code still believes it is polling. The HTTP response carrying progress is
closed. Because feedback is coupled to that response (fact #2) and transient
(fact #1), the browser goes dark even though the harness work continues
unattended and healthy. This is the single most important reason the interface
looks "sleepy" on long tasks: **for tasks longer than the route budget, the
design has no live view at all — the silence after 31 minutes is the
architecture, not the poll interval.**

### 4. There is no re-attach path for a running task

> **Status 2026-12-12: fixed (single-replica scope).** The durable-task
> registry + `GET /api/tasks/progress` + the client re-attach hook (D1) give a
> reloaded page a read path back to a still-running delegation. See D1's status
> block for the scope limits (in-memory, one slot per chat). The text below
> describes the original state.

A page that reloads during a long task cannot recover the live view.
[hooks/use-auto-resume.ts](../chatbot/hooks/use-auto-resume.ts) only calls
`resumeStream()` when the newest persisted message is a bare user message, which
re-invokes the chat route — it does **not** attach to the still-running
durable task's progress. There is no persisted record, on the chatbot side,
of "this chat owns a live task with execution id Y, started at T" that a fresh
page load could query and render against. The durable state lives in the
harness (session JSON, Task Gateway/Hatchet) but the chatbot has no read path
from the browser to it.

### 5. Even while attached, a stable snapshot looks identical to a hang

> **Status 2026-12-12: fixed.** Both durable poll loops now emit a
> `silentSinceS` (seconds since the harness last reported anything genuinely
> new, tracked via a changing status/step/history signature) and a correct
> `elapsedS` on **every** tick. The delegation card renders a live local
> per-second counter (`LiveCounter`) so elapsed time never freezes between
> polls, and shows a "still working, no new output for Xm" hint once silence
> passes 90s. The direct `/chat` path cannot compute `silentSinceS` (no
> per-event timestamps) and leaves it undefined; the hint simply stays hidden
> there and the elapsed counter still ticks. The text below describes the
> original state.

While the stream is still open, the card shows `history` (the harness's deduped
event log) plus a `step N/M · Xm elapsed` caption. But the poll writes a new
`data-waiting-status` on an interval regardless of whether anything actually
changed, and a tool call that internally hangs (the recurring 300-second MCP
client-timeout class of failure, see
[tool-chain-logging.md](tool-chain-logging.md)) produces no
new history lines at all. From the user's side "the LLM is thinking," "a tool
call is stuck," and "the harness is dead" are pixel-for-pixel the same frozen
card.

## The `code-block wrapping` complaint, in context

The user has asked repeatedly to remove the "code-block wrapping" of durable
output. The render path already strips the harness marker prefix
(`Harness report:` / `Task report:`) in
[lib/ai/agent-framework-presentation.ts](../chatbot/lib/ai/agent-framework-presentation.ts)
and hands the body to `MessageResponse`, which renders **markdown** via
Streamdown ([components/ai-elements/message.tsx](../chatbot/components/ai-elements/message.tsx))
— there is no literal ```` ``` ```` fence injected by our code. What the user
still perceives as "a code block" is a durable report arriving as **one large
pre-wrapped blob all at once**, with no incremental reveal, which reads as
monospaced/verbatim against the smooth streaming of normal chat. That is the
same root cause as facts #1–#3 (batch delivery instead of streaming), so it is
fixed by the same decisions below, not by more output-string surgery.

## Architectural decisions

These are the choices that actually move the symptom. D1, D2, D3 and D4
shipped 2026-12-12; D5 (streamed final report) remains open (implement it and
record the outcome here).

**Shipped the same day, after D1–D4 (metrics + abort):**

- **Run metrics on the card.** The harness now records what each generator
  step actually did — every tool call (`pipeline.extract_tool_activity`),
  grouped per step on `TaskState.tool_activity` — and mirrors it (plus
  `model_calls` / `token_usage`) through `/platform/tasks/{id}` and
  `/tasks/session/{id}`. The chatbot card renders a compact metrics strip
  (tool-call counts with per-tool breakdown and failure flags, model calls,
  tokens), and the D1 re-attach channel carries the same fields so a
  refreshed page shows them too. The silence signature now includes tool
  activity, so an actively-tooling run is never labeled "no new output".
- **Fail-fast on step failure.** A failed step stops the task by default
  (`finish_reason: "step_failed"`); `HARNESS_FAIL_FAST=0` restores the old
  continue-anyway behavior. Rationale: a failed step means later steps build
  on a broken premise, and observed live a step-1 failure ground through
  every remaining step while the user could not stop it.
- **User abort control.** Running delegation cards carry a "Stop task"
  button: `POST /api/tasks/cancel?chatId=...` (chatbot, owner-only) proxies
  to the harness's new `POST /platform/tasks/{id}/cancel`, which cancels the
  gateway task, cancels the inner task_runner task at its next step boundary,
  and projects the state to `cancelled` immediately. The chatbot poll loop
  treats `cancelled` as terminal and reports it as a deliberate stop (host
  changes before the abort may already be applied), not a failure.

### D1 — Decouple durable progress from the chat response stream (DONE 2026-12-12)

> **Status 2026-12-12: shipped (subscribe-endpoint shape).**
> `createAgentFrameworkTool`'s execute now registers each delegation in a
> process-level durable-task registry (`registerDurableTask` /
> `getDurableTaskSnapshot` in `delegate-agent-framework.ts`), and a new
> authenticated route `GET /api/tasks/progress?chatId=...`
> (`app/(chat)/api/tasks/progress/route.ts`) serves the latest snapshot.
> On the client, `use-durable-task-progress.ts` polls it every 5s whenever the
> chat shows a running delegation card and feeds snapshots back into the same
> `delegationStatuses` map the in-stream writes populate, so the card keeps
> updating after the original `/api/chat` response closes. The turn-settle
> cleanup in `use-active-chat.tsx` now keeps entries whose delegation is still
> running instead of wiping all of them.
>
> **Accepted scope limits:** the registry is in-memory and per-process. After
> a chatbot restart or behind multiple replicas the endpoint 404s and the
> client falls back to the last status it saw. Full durability (DB-backed
> registry) is the follow-up. The final report for fire-and-reply tasks is
> persisted to the chat when the task settles; incremental report streaming
> (D5) is still open.

The two candidate shapes were a dedicated subscribe stream (SSE or polling
against a chatbot route) or persisted progress events reconstructable from
history. The shipped shape is the subscribe endpoint -- a short polling loop
against `GET /api/tasks/progress`, chosen because it reuses the existing
`delegationStatuses` plumbing with no new client stream machinery.
**The browser -- not the chat route's execute() loop -- now holds the durable
task's live view open.** This is the decision that turns a multi-hour task
from "dark for an hour" into "continuously alive."

### D2 — Give every delegation its own identity (DONE 2026-12-12)

`data-waiting-status` / `WaitingStatusData` now carry a stable key
(`delegationId`, the tool-call id), so concurrent delegations render as
**separate live cards** rather than one overwritten global line. The single
`waitingStatus` slot in
[data-stream-provider.tsx](../chatbot/components/chat/data-stream-provider.tsx)
became a `delegationStatuses` map keyed by tool-call id, cleared when a turn
settles. `delegate-agent-framework.ts` passes the AI SDK's `toolCallId` through
to every progress write; `message.tsx` looks up `delegationStatuses[toolCallId]`
for its own card. Regression test: "delegation progress is keyed by tool-call id
and carries a silence timer" (tests/unit/agent-framework.test.ts).

### D3 — Resolve `maxDuration` (31 min) vs `TASK_MAX_WAIT_MS` (24 h) (DONE 2026-12-12)

> **Status 2026-12-12: shipped as fire-and-reply on the `/durable` path.**
> The `forceDurableDelegation` branch of `app/(chat)/api/chat/route.ts` no
> longer awaits the poll loop. It submits the platform task, registers it for
> the D1 channel, immediately emits a "submitted, running in background"
> assistant message, and closes the response. The task's final report is
> persisted into the chat (`saveMessages`) when it settles, so the outcome
> survives regardless of task length. The in-stream status writes still run
> while the response is open, so nothing regresses for short tasks.
>
> Fallback: if a task is already registered for this chat (the registry holds
> one slot per chat), the old blocking behavior applies instead of losing the
> second task's visibility. The `maxDuration = 1860` route budget and the
> in-stream poll loops (direct-tool delegations) are unchanged; only the
> explicit `/durable` operator path became fire-and-reply. Model-initiated
> `delegateToAgentFramework` calls still block the turn until the tool
> resolves — converting those to fire-and-reply requires a model-facing
> contract change (tool result would become "submitted") and is left as a
> follow-up decision.

> Note 2026-12-12 (superseded later the same day): the D2/D4 work made the
> *attached* window genuinely alive (per-agent cards, ticking elapsed, silence
> hints) but did not extend the window itself. D3/D1 (shipped after) are what
> fix the ~31-minute cap: fire-and-reply for `/durable` plus the browser-owned
> progress channel.

### D4 — Keep liveness visible even when the harness is quiet (DONE 2026-12-12)

- **Done.** Both durable poll loops emit a heartbeat on every tick: `elapsedS`
  is now computed from a real `startedAt` (the direct-task loop previously
  hardcoded `elapsedS: 0`, so the caption could never move), and the card drives
  a local 1s ticker (`LiveCounter` in message.tsx) so the counter advances
  smoothly between polls.
- **Partially done.** Silence is now labeled: `silentSinceS` is tracked from a
  changing status/step/history signature and surfaced as "still working, no new
  output for Xm" past 90s. The finer split of *why* it is quiet (thinking vs a
  specific tool call in flight) needs generator-level events from the harness
  and is not yet available on the `/chat` path.
- **Deferred.** Surfacing live generator activity (tool name as it starts, step
  titles as they begin) rather than poll snapshots depends on D1 (a channel
  that can carry incremental content from the harness).

### D5 — Deliver the final report as streamed sections, not one blob (OPEN)

Stream the verified/partial/failed report incrementally (or reveal it in
sections) so it matches the feel of normal chat and stops reading as a code
block. Ties directly to D1 (a channel that can carry incremental content) and
resolves the recurring wrapping complaint at its root.

## What is *not* the problem

- The harness itself keeps running correctly through all of this; the work is
  real and durable server-side. The gap is purely in how that liveness is
  **streamed back** and **survives stream lifetime**.
- Poll intervals are not the lever. Shortening 6s→2s does nothing once the
  response stream is closed at 31 minutes (D3), and — before D2 landed — did
  nothing at all for concurrent agents overwriting one shared slot.

## Where the code lives

| Concern | File |
| --- | --- |
| Submit + poll loops, progress schema, budgets, durable-task registry | [chatbot/lib/ai/tools/delegate-agent-framework.ts](../chatbot/lib/ai/tools/delegate-agent-framework.ts) |
| Route budget (`maxDuration`), waiting-status writers, `/durable` fire-and-reply | [chatbot/app/(chat)/api/chat/route.ts](../chatbot/app/(chat)/api/chat/route.ts) |
| Browser-owned progress channel (D1 endpoint) | [chatbot/app/(chat)/api/tasks/progress/route.ts](../chatbot/app/(chat)/api/tasks/progress/route.ts) |
| Client re-attach polling (D1 hook) | [chatbot/hooks/use-durable-task-progress.ts](../chatbot/hooks/use-durable-task-progress.ts) |
| Global waiting-status state slot | [chatbot/components/chat/data-stream-provider.tsx](../chatbot/components/chat/data-stream-provider.tsx) |
| Client ingest (`onData`), resume, clear-on-status | [chatbot/hooks/use-active-chat.tsx](../chatbot/hooks/use-active-chat.tsx) |
| Auto-resume (re-triggers route, not re-attach) | [chatbot/hooks/use-auto-resume.ts](../chatbot/hooks/use-auto-resume.ts) |
| Progress card + step rendering | [chatbot/components/chat/message.tsx](../chatbot/components/chat/message.tsx) |
| Report prefix stripping / presentation | [chatbot/lib/ai/agent-framework-presentation.ts](../chatbot/lib/ai/agent-framework-presentation.ts) |
| `WaitingStatusData` / `CustomUIDataTypes` shape | [chatbot/lib/types.ts](../chatbot/lib/types.ts) |

Related: [long-running-project-work.md](long-running-project-work.md) (session
lifecycle and completion contract), [agent-task-routing.md](agent-task-routing.md)
(how a request reaches the durable path), [tool-chain-logging.md](tool-chain-logging.md)
(tracing a hung tool call inside a silent window).

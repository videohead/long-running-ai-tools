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

## Open architectural decisions (make these explicitly)

These are the choices that actually move the symptom. They are unresolved by
design today; pick and record a decision for each here before implementing.

### D1 — Decouple durable progress from the chat response stream

Progress must have its own channel the browser owns, independent of the one POST
that started the work. Candidate shapes (choose one):

- **Subscribe endpoint:** the browser opens a dedicated stream (SSE, or an SWR/
  polling loop) against a chatbot route like `GET /api/tasks/{executionId}/events`
  that proxies the harness progress endpoints. Survives the 31-min route limit,
  survives refresh, scales to many tasks.
- **Persisted progress events:** write progress into the message/chat so the card
  is reconstructable from history on load rather than only from a live stream.

Either way, **the browser — not the chat route's execute() loop — must be the
one holding the durable task's live view open.** This is the decision that turns
a multi-hour task from "dark for an hour" into "continuously alive."

### D2 — Give every delegation its own identity

`data-waiting-status` / `WaitingStatusData` need a stable key (execution id /
toolCallId / task id) so multiple concurrent agents render as **separate live
cards**, not one overwritten global line. The single `waitingStatus` slot in
[data-stream-provider.tsx](../chatbot/components/chat/data-stream-provider.tsx)
must become a keyed map. This is required before "several agents at once" can
look like several agents.

### D3 — Resolve `maxDuration` (31 min) vs `TASK_MAX_WAIT_MS` (24 h)

They cannot both be the contract. Recommended: make the durable path **fire-and-
reply** — submit, return an execution id to the client promptly, and let a live
task card poll the D1 subscribe endpoint for as long as the task runs. Holding
one `/api/chat` response open for hours (raising `maxDuration`) is fragile
through Traefik and cannot survive refresh, so treat it only as a stopgap. Until
D1 lands, at minimum document that durable visibility ends at ~31 minutes.

### D4 — Keep liveness visible even when the harness is quiet

- Emit a heartbeat (elapsed-time counter, "still on step N") on every tick even
  if `history` is unchanged, so a frozen task never looks identical to a hung one.
- Surface generator-level activity (current tool being called, step titles as
  they start) rather than only poll-derived snapshots, so the durable path keeps
  some of the "watch it work" quality of normal chat.
- Distinguish "thinking" / "tool call in flight" / "no response from harness" in
  the card so silence has a labeled cause.

### D5 — Deliver the final report as streamed sections, not one blob

Stream the verified/partial/failed report incrementally (or reveal it in
sections) so it matches the feel of normal chat and stops reading as a code
block. Ties directly to D1 (a channel that can carry incremental content) and
resolves the recurring wrapping complaint at its root.

## What is *not* the problem

- The harness itself keeps running correctly through all of this; the work is
  real and durable server-side. The gap is purely in how that liveness is
  **streamed back** and **survives stream lifetime**.
- Poll intervals are not the lever. Shortening 6s→2s does nothing once the
  response stream is closed at 31 minutes (D3) or once several agents overwrite
  one slot (D2).

## Where the code lives

| Concern | File |
| --- | --- |
| Submit + poll loops, progress schema, budgets | [chatbot/lib/ai/tools/delegate-agent-framework.ts](../chatbot/lib/ai/tools/delegate-agent-framework.ts) |
| Route budget (`maxDuration`), waiting-status writers, `/durable` path | [chatbot/app/(chat)/api/chat/route.ts](../chatbot/app/(chat)/api/chat/route.ts) |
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

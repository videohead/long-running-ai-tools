#!/usr/bin/env python3
"""Replay stored chatbot session initiations (and derived variants) through the
orchestrated platform pipeline to measure whether the new plan->fan-out->child
task flow improves outcomes vs. the old monolithic behavior.

Corpus: the real, substantive initiations from chatbot-auth-db (skipping pure
"test"/noise), plus derived requests aimed at /opt/dev-projects. Each request is
submitted to POST /platform/tasks and polled to a terminal state. We record the
NEW orchestration signal -- mode, child task count, per-step verdicts, plan doc
write, and readable labels -- alongside the classic outcome fields, so the
review can answer "did the same chat initiations get better results?".

Usage:
  python eval_session_replay.py --budget-s 900 --out /tmp/eval-replay
  python eval_session_replay.py --budget-s 300 --only project --out /tmp/eval-replay
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path

HARNESS = "http://127.0.0.1:8000"

# Curated from the 23 stored chatbot initiations. "kind" groups them:
#   trivial  - one-action asks; should stay MONOLITHIC (no wasteful fan-out)
#   project  - real /opt/dev-projects work; should ORCHESTRATE when multi-step
#   knowledge- Q&A; single-step, monolithic
#   derived  - synthesized variants targeting dev-projects (the user's focus)
CORPUS: list[dict] = [
    {
        "id": "list-opt",
        "kind": "trivial",
        "source": "4b729bb7 / 9485145b",
        "message": "Can you list the directories in /opt?",
    },
    {
        "id": "morphazoid-inventory",
        "kind": "project",
        "source": "a819020a",
        "message": (
            "Can you provide an inventory of all of the instruments in the "
            "/opt/dev-projects/morphazoid project and compare them to existing "
            "known instruments?"
        ),
    },
    {
        "id": "videobrain-asset-chain",
        "kind": "project",
        "source": "6759e88a",
        "message": (
            "The 3d asset tool in /opt/dev-projects/videobrain has an assetScene "
            "output, but there does not seem to be a signal chain to connect an "
            "assetScene output to a 3d render. Investigate the project and report "
            "what signal chain is missing and where it would connect."
        ),
    },
    {
        "id": "videobrain-read-instructions",
        "kind": "trivial",
        "source": "8e73cdea",
        "message": "Can you read the .github/instructions folder on /opt/dev-projects/videobrain?",
    },
    {
        "id": "videobrain-docs-review",
        "kind": "project",
        "source": "8e66cc0e",
        "message": (
            "I pushed pretty hard on /opt/dev-projects/videobrain last night but "
            "quit before reviewing and revising the documentation. Review recent "
            "changes and revise the documentation, then set up next steps."
        ),
    },
    {
        "id": "knowledge-defoe",
        "kind": "knowledge",
        "source": "adc06f61",
        "message": "What can you tell me about the author Daniel Defoe?",
    },
    # Derived requests (synthesized, aimed at the user's active dev-projects).
    {
        "id": "derived-play-platform-concepts",
        "kind": "derived",
        "source": "synthesized",
        "message": (
            "@play-platform Survey /opt/dev-projects/play-platform and list the "
            "game concepts under .github/game-concepts that do not already have a "
            "game directory. Report the shortlist only; do not build anything."
        ),
    },
    {
        "id": "derived-audiobrain-structure",
        "kind": "derived",
        "source": "synthesized",
        "message": (
            "Read /opt/dev-projects/audiobrain/AGENTS.md and the top-level source "
            "layout, then summarize the project's architecture in up to 8 bullets."
        ),
    },
]


def _post(path: str, payload: dict, timeout: int = 60) -> dict:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{HARNESS}{path}", data=body, headers={"Content-Type": "application/json"}
    )
    return json.load(urllib.request.urlopen(req, timeout=timeout))


def _get(path: str, timeout: int = 30) -> dict:
    req = urllib.request.Request(f"{HARNESS}{path}")
    return json.load(urllib.request.urlopen(req, timeout=timeout))


@dataclass
class ReplayTrace:
    req_id: str
    kind: str
    source: str
    session_id: str
    submit_ok: bool = False
    submit_error: str | None = None
    status: str = "unknown"
    verdict: str | None = None
    finish_reason: str | None = None
    error: str | None = None
    duration_s: float = 0.0
    # Orchestration signal (NEW)
    mode: str = ""
    plan_steps: int = 0
    plan_doc_written: bool = False
    child_task_count: int = 0
    child_verdicts: list[str] = field(default_factory=list)
    # classic metrics
    tool_calls: int = 0
    tool_errors: int = 0
    polls: int = 0
    _seen_seq: set = field(default_factory=set, repr=False)


def run_request(item: dict, model: str | None, budget_s: int, poll_s: float) -> ReplayTrace:
    session_id = f"replay-{item['id']}-{uuid.uuid4().hex[:6]}"
    t = ReplayTrace(
        req_id=item["id"], kind=item["kind"], source=item["source"], session_id=session_id
    )
    started = time.monotonic()
    payload = {
        "message": item["message"],
        "subject_id": "eval-replay",
        "session_id": session_id,
        "run_id": uuid.uuid4().hex,
    }
    if model:
        payload["model"] = model
    try:
        _post("/platform/tasks", payload, timeout=60)
        t.submit_ok = True
    except Exception as exc:  # noqa: BLE001
        t.submit_error = f"{type(exc).__name__}: {exc}"
        t.status = "submit_failed"
        return t

    while True:
        t.polls += 1
        try:
            state = _get(f"/platform/tasks/{session_id}?subject_id=eval-replay", timeout=30)
        except Exception:
            state = {}
        t.status = state.get("status", "unknown")
        t.verdict = state.get("verdict")
        t.finish_reason = state.get("finish_reason")
        t.error = (state.get("error") or "")[:300] or None

        # Orchestration fields
        t.mode = state.get("mode") or ""
        plan = state.get("plan") or []
        t.plan_steps = len(plan)
        t.plan_doc_written = bool(state.get("plan_doc_id"))
        children = state.get("child_task_ids") or []
        t.child_task_count = len(children)
        child_statuses = state.get("child_statuses") or {}
        t.child_verdicts = [
            str(v.get("verdict")) for v in child_statuses.values() if v.get("verdict")
        ]

        for entry in state.get("call_ledger") or []:
            seq = entry.get("seq")
            if seq in t._seen_seq:
                continue
            t._seen_seq.add(seq)
            t.tool_calls += 1
            if entry.get("error"):
                t.tool_errors += 1

        if t.status in ("completed", "verified", "partial", "failed", "cancelled"):
            break
        if time.monotonic() - started > budget_s:
            t.status = "budget_exceeded"
            t.finish_reason = "eval_timeout"
            break
        time.sleep(poll_s)

    t.duration_s = round(time.monotonic() - started, 1)
    return t


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget-s", type=int, default=900)
    ap.add_argument("--poll-s", type=float, default=5.0)
    ap.add_argument("--model", default=None, help="force a model; default uses harness default")
    ap.add_argument("--only", choices=["trivial", "project", "knowledge", "derived"], default=None)
    ap.add_argument("--out", default="/tmp/eval-replay")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    corpus = [c for c in CORPUS if not args.only or c["kind"] == args.only]

    print(f"Replaying {len(corpus)} requests (budget {args.budget_s}s each) -> {out}")
    results: list[ReplayTrace] = []
    for item in corpus:
        print(f"[{item['kind']:9}] {item['id']:32} ...", flush=True)
        t = run_request(item, args.model, args.budget_s, args.poll_s)
        results.append(t)
        print(
            f"    -> {t.status:16} verdict={t.verdict} mode={t.mode} "
            f"steps={t.plan_steps} children={t.child_task_count} "
            f"doc={'Y' if t.plan_doc_written else 'N'} tools={t.tool_calls} "
            f"err={t.tool_errors} {t.duration_s}s",
            flush=True,
        )

    # traces.jsonl
    with (out / "traces.jsonl").open("w") as fh:
        for t in results:
            fh.write(json.dumps({k: v for k, v in t.__dict__.items() if not k.startswith("_")}) + "\n")

    # SUMMARY.md
    lines = ["# Session Replay Summary", ""]
    lines.append("| request | kind | status | verdict | mode | steps | children | doc | tools | err | s |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for t in results:
        lines.append(
            f"| {t.req_id} | {t.kind} | {t.status} | {t.verdict or '-'} | {t.mode} | "
            f"{t.plan_steps} | {t.child_task_count} | {'Y' if t.plan_doc_written else 'N'} | "
            f"{t.tool_calls} | {t.tool_errors} | {t.duration_s} |"
        )
    orch = sum(1 for t in results if t.mode == "orchestrated")
    mono = sum(1 for t in results if t.mode == "monolithic")
    ok = sum(1 for t in results if t.status in ("completed", "verified", "partial"))
    lines += [
        "",
        f"- terminal-ok: {ok}/{len(results)}",
        f"- orchestrated: {orch}, monolithic: {mono}",
        f"- plans written to PG/vector: {sum(1 for t in results if t.plan_doc_written)}/{len(results)}",
        f"- total tool errors: {sum(t.tool_errors for t in results)}",
    ]
    (out / "SUMMARY.md").write_text("\n".join(lines))
    print("\n" + "\n".join(lines[-4:]))
    print(f"Wrote {out/'SUMMARY.md'} and traces.jsonl")


if __name__ == "__main__":
    main()

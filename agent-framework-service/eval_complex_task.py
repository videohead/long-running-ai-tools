#!/usr/bin/env python3
"""Traced multi-model evaluation of a complex, multi-step @project task.

Submits the SAME long task to the SAME harness under DIFFERENT models and polls
the platform task state to capture a per-model, per-step, per-tool-call trace
(run-ledger), live tok/s, token usage, and the final verdict. The point is
traceability: run one prompt across Qwen4 / Kimi K3 / Claude Opus and see exactly
where each succeeds or fails, with the tool calls and metrics to prove it.

This drives the harness directly (POST /platform/tasks + GET /platform/tasks/
{session_id}) -- NOT a browser -- because a ~90-minute task must not ride a
browser page that can time out or abort. The trace comes from the harness's own
run-ledger, so every tool call is accounted for.

Usage:
  python eval_complex_task.py --models local/spark-qwen4-35b-a3b-basalt \
      nvidia/moonshotai/kimi-k3 aws/anthropic/claude-opus-5 \
      --budget-s 5400 --out /tmp/eval-complex
  # or a quick smoke with a shorter budget:
  python eval_complex_task.py --models local/spark-qwen4-35b-a3b-basalt --budget-s 600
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

TASK = (
    "@play-platform There are a bunch of game concepts in an MD file at "
    "/opt/dev-projects/play-platform/.github/game-concepts/ that need to be "
    "developed and integrated into this project. Select one game from the list "
    "that does not already exist and create it."
)

# Per-model poll/timeout budgets. The complex task is expected to take ~90 min
# on the capable models; the budget is a hard cap so a hang fails instead of
# running forever.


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
class ModelTrace:
    model: str
    session_id: str
    submit_ok: bool = False
    submit_error: str | None = None
    status: str = "unknown"
    verdict: str | None = None
    finish_reason: str | None = None
    duration_s: float = 0.0
    # Tracing
    step_events: list[dict] = field(default_factory=list)  # step transitions
    tool_calls: list[dict] = field(default_factory=list)  # run-ledger entries
    max_tok_per_s: float = 0.0
    total_tokens: int = 0
    model_calls: int = 0
    tool_error_count: int = 0
    malformed_call_count: int = 0
    polls: int = 0
    _seen_ledger_seq: set = field(default_factory=set, repr=False)


def _classify_ledger_entry(entry: dict) -> str | None:
    """Tag a run-ledger entry if it looks like a malformed/failed call."""
    name = str(entry.get("name", ""))
    if entry.get("error"):
        return "tool_error"
    # malformed: XML leak markers in a serialized arg echo, if present
    blob = json.dumps(entry, default=str)
    if "</parameter>" in blob or "<parameter=" in blob:
        return "malformed_call"
    return None


def run_model(model: str, budget_s: int, poll_s: float, out: Path) -> ModelTrace:
    session_id = f"eval-{model.split('/')[-1]}-{uuid.uuid4().hex[:8]}"
    trace = ModelTrace(model=model, session_id=session_id)
    started = time.monotonic()

    # Submit the task (async 202).
    try:
        resp = _post(
            "/platform/tasks",
            {
                "message": TASK,
                "subject_id": "eval-harness",
                "session_id": session_id,
                "run_id": uuid.uuid4().hex,
                "model": model,
            },
            timeout=60,
        )
        trace.submit_ok = True
    except Exception as exc:  # noqa: BLE001
        trace.submit_error = f"{type(exc).__name__}: {exc}"
        trace.status = "submit_failed"
        return trace

    # Poll the task state until terminal or budget.
    while True:
        trace.polls += 1
        try:
            # subject_id is required by the status endpoint.
            state = _get(
                f"/platform/tasks/{session_id}?subject_id=eval-harness", timeout=30
            )
        except Exception:
            state = {}
        status = state.get("status", "unknown")
        trace.status = status
        trace.verdict = state.get("verdict")
        trace.finish_reason = state.get("finish_reason")

        # run-ledger: collect new tool/model calls by seq
        for entry in state.get("call_ledger") or []:
            seq = entry.get("seq")
            if seq in trace._seen_ledger_seq:
                continue
            trace._seen_ledger_seq.add(seq)
            trace.tool_calls.append(entry)
            tag = _classify_ledger_entry(entry)
            if tag == "tool_error":
                trace.tool_error_count += 1
            elif tag == "malformed_call":
                trace.malformed_call_count += 1

        # step transitions
        ss = state.get("step_status") or {}
        cur = ss.get("current_step")
        if cur and (not trace.step_events or trace.step_events[-1].get("step") != cur):
            trace.step_events.append(
                {"step": cur, "of": ss.get("total_steps"), "at_s": round(time.monotonic() - started, 1)}
            )

        # live tok/s + token totals
        rs = state.get("runner_status") or {}
        rate = rs.get("tokens_per_s")
        if isinstance(rate, (int, float)) and rate > trace.max_tok_per_s:
            trace.max_tok_per_s = round(rate, 1)
        tu = state.get("token_usage") or {}
        total = tu.get("total_token_count")
        if isinstance(total, int):
            trace.total_tokens = total
        mc = state.get("model_calls")
        if isinstance(mc, int):
            trace.model_calls = mc

        if status in ("completed", "verified", "partial", "failed", "cancelled"):
            break
        if time.monotonic() - started > budget_s:
            trace.status = "budget_exceeded"
            trace.finish_reason = "eval_timeout"
            break
        time.sleep(poll_s)

    trace.duration_s = round(time.monotonic() - started, 1)
    return trace


def write_report(traces: list[ModelTrace], out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    # Full JSONL per model
    with open(out / "traces.jsonl", "w") as fh:
        for t in traces:
            fh.write(json.dumps(
                {
                    "model": t.model,
                    "session_id": t.session_id,
                    "submit_ok": t.submit_ok,
                    "submit_error": t.submit_error,
                    "status": t.status,
                    "verdict": t.verdict,
                    "finish_reason": t.finish_reason,
                    "duration_s": t.duration_s,
                    "polls": t.polls,
                    "steps": t.step_events,
                    "tool_call_count": len(t.tool_calls),
                    "tool_error_count": t.tool_error_count,
                    "malformed_call_count": t.malformed_call_count,
                    "max_tok_per_s": t.max_tok_per_s,
                    "total_tokens": t.total_tokens,
                    "model_calls": t.model_calls,
                    "tool_calls": t.tool_calls,
                },
                default=str,
            ) + "\n")
    # Human summary
    lines = ["# Complex task eval — per-model comparison", ""]
    lines.append(f"Task: {TASK[:120]}…")
    lines.append("")
    lines.append("| model | status | verdict | duration | tool calls | tool errs | malformed | max tok/s | tokens |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for t in traces:
        lines.append(
            f"| {t.model} | {t.status} | {t.verdict or '-'} | {t.duration_s:.0f}s | "
            f"{len(t.tool_calls)} | {t.tool_error_count} | {t.malformed_call_count} | "
            f"{t.max_tok_per_s} | {t.total_tokens} |"
        )
    (out / "SUMMARY.md").write_text("\n".join(lines))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--budget-s", type=int, default=5400)
    ap.add_argument("--poll-s", type=float, default=10.0)
    ap.add_argument("--out", default="/tmp/eval-complex")
    ap.add_argument("--sequential", action="store_true", help="run models one at a time (default)")
    args = ap.parse_args()

    out = Path(args.out)
    traces: list[ModelTrace] = []
    # Sequential by default: parallel runs on one local runner would contend and
    # skew the tok/s + duration metrics. Remote models could parallelize later.
    for model in args.models:
        print(f"[eval] starting model={model} budget={args.budget_s}s", flush=True)
        t = run_model(model, args.budget_s, args.poll_s, out)
        traces.append(t)
        print(
            f"[eval] done model={model} status={t.status} verdict={t.verdict} "
            f"dur={t.duration_s}s tools={len(t.tool_calls)} errs={t.tool_error_count} "
            f"malformed={t.malformed_call_count} max_tokps={t.max_tok_per_s} tokens={t.total_tokens}",
            flush=True,
        )
        write_report(traces, out)  # incremental so a long run keeps partials
    write_report(traces, out)
    print(f"[eval] report written to {out}/SUMMARY.md and traces.jsonl", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

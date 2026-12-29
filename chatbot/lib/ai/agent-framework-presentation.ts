const REPORT_MARKERS = ["\nTask report:\n", "\nHarness report:\n"];

const FAILURE_PREFIXES = [
  "Agent Framework returned HTTP",
  "The Agent Framework request timed out.",
  "The Agent Framework request failed",
  "The Agent Framework task failed:",
  "The durable task completed without a passing verification",
  "Lost contact with the Agent Framework harness",
  "The Agent Framework harness returned repeated errors",
  "The Agent Framework harness returned repeatedly malformed responses",
];

const DURABLE_RESULT_PREFIXES = [
  "The durable task completed and MAF verified the evidence",
  "The durable task completed without a passing verification",
];

export type AgentFrameworkPresentation = {
  content: string;
  isFailure: boolean;
  kind: "failure" | "markdown";
  verdict?: "PASS" | "PARTIAL" | "FAIL";
  verification?: string;
};

const PLATFORM_FAILURE_RE = /task_platform_failure=(\{[^\n]+\})/;

function platformFailurePresentation(
  text: string
): AgentFrameworkPresentation | null {
  const marker = text.match(PLATFORM_FAILURE_RE);
  if (!marker) {
    return null;
  }
  let payload: Record<string, unknown> | undefined;
  try {
    const decoded: unknown = JSON.parse(marker[1]);
    if (decoded && typeof decoded === "object") {
      payload = decoded as Record<string, unknown>;
    }
  } catch {
    // Fall through to the legacy summary below.
  }
  const code = String(payload?.code ?? "execution.unknown");
  const summary = String(
    payload?.summary ?? "Agent Framework execution failed before completion."
  );
  const retryable = payload?.retryable === true;
  const ambiguous = payload?.outcome_ambiguous !== false;
  const legacyUnknown = code === "execution.unknown";
  // A dependency.unavailable failure almost always means the harness (or one of
  // its mesh peers) was mid-restart when the task tried to start -- a transient,
  // self-recovering state. Reframe it so the user knows to retry in a few
  // seconds rather than reading it as a hard outage.
  const dependencyDown = code === "dependency.unavailable";
  const content = legacyUnknown
    ? [
        "Agent Framework could not complete this task.",
        "The recorded platform error was unclassified, so the original chat did not identify the failing stage.",
        "For this recorded run, operator diagnostics later identified a planner model timeout while waiting on LiteLLM; no plan or host work started.",
        "Safe to retry now. If it fails again, use the correlation ID in the task details rather than retrying blindly.",
      ].join("\n\n")
    : dependencyDown
      ? [
          "The Agent Framework was restarting (or a dependency was briefly unreachable) when this task tried to start — a transient state, not a hard failure.",
          "No project files were changed.",
          "Wait a few seconds and retry; it should pick up cleanly.",
        ].join("\n\n")
    : [
        summary,
        `Failure code: ${code}`,
        retryable && !ambiguous
          ? "Safe to retry."
          : ambiguous
            ? "Review partial changes before retrying."
            : "Retry only after correcting the reported cause.",
      ].join("\n\n");
  return { content, isFailure: true, kind: "failure" };
}

export function presentAgentFrameworkOutput(
  output: string
): AgentFrameworkPresentation {
  const text = output.trim();
  const wrapperVerdict = /^(?:The durable task |The Agent Framework task |Agent Framework run)[^\n]*\bverdict: (PASS|PARTIAL|FAIL)\b/.exec(text)?.[1] as AgentFrameworkPresentation["verdict"];
  const verificationStart = text.search(/^## Verification:/m);
  const verification = verificationStart >= 0 ? text.slice(verificationStart).trim() : undefined;
  const reportText = verificationStart >= 0 ? text.slice(0, verificationStart).trim() : text;
  const platformFailure = platformFailurePresentation(text);
  if (platformFailure) {
    return platformFailure;
  }
  const isFailure = FAILURE_PREFIXES.some((prefix) => text.startsWith(prefix));

  for (const marker of REPORT_MARKERS) {
    const markerIndex = reportText.indexOf(marker);
    if (markerIndex >= 0) {
      return {
        content: reportText.slice(markerIndex + marker.length).trim(),
        isFailure,
        kind: "markdown",
        verdict: wrapperVerdict,
        verification,
      };
    }
  }

  if (DURABLE_RESULT_PREFIXES.some((prefix) => text.startsWith(prefix))) {
    const reportStart = reportText.indexOf("\n## ");
    if (reportStart >= 0) {
      return {
        content: reportText.slice(reportStart + 1).trim(),
        isFailure,
        kind: "markdown",
        verdict: wrapperVerdict,
        verification,
      };
    }
    const firstLineEnd = reportText.indexOf("\n");
    if (firstLineEnd >= 0) {
      return {
        content: reportText.slice(firstLineEnd + 1).trim(),
        isFailure,
        kind: "markdown",
        verdict: wrapperVerdict,
        verification,
      };
    }
  }

  return { content: wrapperVerdict ? reportText : text, isFailure, kind: "markdown", verdict: wrapperVerdict, verification: wrapperVerdict ? verification : undefined };
}

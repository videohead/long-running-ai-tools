import { auth } from "@/app/(auth)/auth";
import { getChatById, getDurableReference, hasDurableReport, saveDurableReport } from "@/lib/db/queries";
import { getDurableTaskSnapshot } from "@/lib/ai/tools/delegate-agent-framework";
import { AGENT_FRAMEWORK_URL } from "@/lib/ai/harness-url";
import { recoverDurableState } from "@/lib/ai/durable-delivery";
import { logger } from "@/lib/logger";

// D1: the browser-owned durable-progress channel (see
// core-services/docs/durable-progress-streaming.md). While a durable task
// runs, the /api/chat response that started it is not a safe carrier: it
// dies at the route's ~31-minute budget, on refresh, or on navigation. This
// endpoint answers from the in-process durable-task registry so a reloaded
// page can re-attach and keep the delegation card alive.
//
// Scope: single-replica deployments. The registry is in-memory per process,
// so after a restart or behind multiple replicas this returns 404 and the
// client falls back to the last status it received. Durable persistence of
// the registry is a tracked follow-up.
// No route-segment config (`dynamic`, `revalidate`) here: this Next config
// enables cacheComponents, which rejects segment config at build time. The
// route is dynamic by construction anyway -- it reads searchParams and
// awaits auth(), neither of which is cacheable.
export async function GET(request: Request) {
  const { searchParams } = new URL(request.url);
  const chatId = searchParams.get("chatId");

  if (!chatId) {
    return Response.json({ error: "chatId required" }, { status: 400 });
  }

  const [session, chat] = await Promise.all([
    auth(),
    getChatById({ id: chatId }),
  ]);

  if (
    !session?.user ||
    !chat ||
    session.user.id !== chat.userId
  ) {
    return Response.json({ error: "forbidden" }, { status: 403 });
  }

  const snapshot = getDurableTaskSnapshot(chatId);
  if (snapshot && snapshot.taskStatus !== "delivery_failed") {
    return Response.json(snapshot);
  }
  try {
    const reference = await getDurableReference(chatId);
    if (!reference) return Response.json({ error: "no active durable task" }, { status: 404 });
    if (await hasDurableReport(chatId, reference.reportId)) {
      return Response.json({ delegationId: `durable-${reference.runId}`, terminal: true, status: "completed", message: "Task report is saved." });
    }
    const response = await fetch(`${AGENT_FRAMEWORK_URL}/platform/tasks/${encodeURIComponent(chatId)}?subject_id=${encodeURIComponent(session.user.id)}`, { signal: AbortSignal.timeout(15000) });
    if (!response.ok) throw new Error(`Task recovery returned HTTP ${response.status}`);
    const recovered = recoverDurableState(await response.json(), chatId, reference);
    if (recovered.report !== null) await saveDurableReport(chatId, reference, recovered.report, recovered.model);
    return Response.json(recovered.snapshot);
  } catch (error) {
    logger.warn("chat.durable.recovery_failed", { chatId, error });
    return Response.json({ error: "Task state could not be recovered yet. No work was resubmitted." }, { status: 503 });
  }
}
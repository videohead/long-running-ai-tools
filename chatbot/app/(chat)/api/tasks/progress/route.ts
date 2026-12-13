import { auth } from "@/app/(auth)/auth";
import { getChatById } from "@/lib/db/queries";
import { getDurableTaskSnapshot } from "@/lib/ai/tools/delegate-agent-framework";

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
  if (!snapshot) {
    // No durable task is registered for this chat right now. Distinguish
    // "gone" from "broken" so the client can stop polling quietly.
    return Response.json({ error: "no active durable task" }, { status: 404 });
  }

  return Response.json(snapshot);
}
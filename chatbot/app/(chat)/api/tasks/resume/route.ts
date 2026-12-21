import { auth } from "@/app/(auth)/auth";
import { AGENT_FRAMEWORK_URL } from "@/lib/ai/harness-url";
import { getChatById } from "@/lib/db/queries";

export async function POST(request: Request) {
  const chatId = new URL(request.url).searchParams.get("chatId");
  if (!chatId) {
    return Response.json({ error: "chatId required" }, { status: 400 });
  }
  const [session, chat] = await Promise.all([auth(), getChatById({ id: chatId })]);
  if (!session?.user || !chat || session.user.id !== chat.userId) {
    return Response.json({ error: "forbidden" }, { status: 403 });
  }
  const body = await request.json().catch(() => null);
  const correction = body?.user_input;
  if (typeof correction !== "string" || !correction.trim() || correction.length > 4000) {
    return Response.json({ error: "Enter a correction of 1 to 4000 characters." }, { status: 400 });
  }
  try {
    const response = await fetch(
      `${AGENT_FRAMEWORK_URL}/platform/tasks/${encodeURIComponent(chatId)}/resume?subject_id=${encodeURIComponent(session.user.id)}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_input: correction.trim() }),
        signal: AbortSignal.timeout(15_000),
      }
    );
    if (!response.ok) {
      return Response.json({ error: "Could not resume this paused task. Check its current status." },
        { status: response.status === 409 ? 409 : 502 });
    }
    return Response.json(await response.json());
  } catch {
    return Response.json({ error: "Harness unreachable. The task may still be paused." }, { status: 502 });
  }
}
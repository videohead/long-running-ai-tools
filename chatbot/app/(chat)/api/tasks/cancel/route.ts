import { auth } from "@/app/(auth)/auth";
import { AGENT_FRAMEWORK_URL } from "@/lib/ai/harness-url";
import { getChatById } from "@/lib/db/queries";

// User-facing abort control for a running durable delegation (the "stop"
// button on the delegation card). Proxies to the harness's platform-task
// cancel endpoint, which cancels the gateway task and the underlying
// task_runner task at its next step boundary, and projects the state to
// "cancelled" so the chatbot's poll loop and card see the terminal state
// immediately.
//
// Authorization mirrors the D1 progress endpoint: only the chat's owner may
// abort its delegations. The harness additionally checks the subject id on
// its side.
export async function POST(request: Request) {
  const { searchParams } = new URL(request.url);
  const chatId = searchParams.get("chatId");

  if (!chatId) {
    return Response.json({ error: "chatId required" }, { status: 400 });
  }

  const [session, chat] = await Promise.all([
    auth(),
    getChatById({ id: chatId }),
  ]);

  if (!session?.user || !chat || session.user.id !== chat.userId) {
    return Response.json({ error: "forbidden" }, { status: 403 });
  }

  let response: Response;
  try {
    response = await fetch(
      `${AGENT_FRAMEWORK_URL}/platform/tasks/${encodeURIComponent(chatId)}/cancel?subject_id=${encodeURIComponent(session.user.id)}`,
      { method: "POST", signal: AbortSignal.timeout(15_000) }
    );
  } catch {
    return Response.json(
      { error: "harness unreachable; the task may still be running" },
      { status: 502 }
    );
  }

  if (!response.ok) {
    // 404 means nothing is running for this chat (already settled or never
    // started); surface it as a benign "nothing to stop" rather than an error.
    const status = response.status === 404 ? 404 : 502;
    return Response.json(
      {
        error:
          response.status === 404
            ? "No running durable task to stop."
            : "Harness could not cancel the task.",
      },
      { status }
    );
  }

  return Response.json(await response.json());
}
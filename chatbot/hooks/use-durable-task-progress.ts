"use client";

import { useEffect } from "react";
import { useDataStream } from "@/components/chat/data-stream-provider";

// D1: the browser-owned durable-progress channel.
//
// The /api/chat response that started a durable delegation is not a safe
// liveness carrier: it dies at the route's ~31-minute budget, on refresh, or
// on navigation, while the harness task keeps running server-side. This hook
// polls GET /api/tasks/progress?chatId=... and feeds every snapshot back
// into the per-delegation status map (the same slot the in-stream
// data-waiting-status writes populate), so the delegation card keeps
// updating regardless of what happened to the original response.
//
// Polling only runs while the chat shows a running delegation card. A 404
// means no task is registered for this chat (settled, or this process does
// not own it) and polling stops until a new delegation appears.
const PROGRESS_REATTACH_INTERVAL_MS = 5000;

export function useDurableTaskReattach(
  chatId: string,
  enabled: boolean,
  onComplete: () => Promise<void>
) {
  const { recordDelegationStatus } = useDataStream();

  useEffect(() => {
    if (!enabled) {
      return;
    }
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const poll = async () => {
      if (stopped) {
        return;
      }
      try {
        const response = await fetch(
          `${process.env.NEXT_PUBLIC_BASE_PATH ?? ""}/api/tasks/progress?chatId=${encodeURIComponent(chatId)}`
        );
        if (response.ok) {
          const snapshot = (await response.json()) as {
            delegationId?: string;
            elapsedS?: number;
            history?: string[];
            iteration?: number;
            maxIterations?: number;
            message?: string;
            modelCalls?: number;
            narration?: string[];
            runnerBusy?: boolean;
            runnerTokensPerS?: number;
            silentSinceS?: number;
            status?: string;
            terminal?: boolean;
            tokensUsed?: number;
            toolActivity?: Array<{ error: boolean; step: number; tool: string }>;
          };
          if (snapshot.delegationId && snapshot.message) {
            recordDelegationStatus({
              delegationId: snapshot.delegationId,
              elapsedS: snapshot.elapsedS,
              history: snapshot.history,
              iteration: snapshot.iteration,
              maxIterations: snapshot.maxIterations,
              message: snapshot.message,
              modelCalls: snapshot.modelCalls,
              modelId: "",
              modelName: "",
              narration: snapshot.narration,
              phase: "thinking",
              runnerBusy: snapshot.runnerBusy,
              runnerTokensPerS: snapshot.runnerTokensPerS,
              silentSinceS: snapshot.silentSinceS,
              tokensUsed: snapshot.tokensUsed,
              toolActivity: snapshot.toolActivity,
            });
          }
          if (snapshot.terminal) {
            await onComplete();
            return;
          }
        } else if (response.status === 404 || response.status === 403) {
          await onComplete();
          return;
        }
      } catch {
        // Network blip: keep polling; the harness snapshot is idempotent.
      }
      if (!stopped) {
        timer = setTimeout(poll, PROGRESS_REATTACH_INTERVAL_MS);
      }
    };

    void poll();
    return () => {
      stopped = true;
      if (timer) {
        clearTimeout(timer);
      }
    };
  }, [chatId, enabled, onComplete, recordDelegationStatus]);
}
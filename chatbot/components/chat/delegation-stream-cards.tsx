"use client";

import {
  ActivityIcon,
  BrainIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  CircleDashedIcon,
  EyeIcon,
  EyeOffIcon,
  WrenchIcon,
  XCircleIcon,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Shimmer } from "../ai-elements/shimmer";
import { cn } from "@/lib/utils";
import type { WaitingStatusData } from "@/lib/types";

// ---------------------------------------------------------------------------
// DelegationStreamCards
//
// A horizontal carousel of live cards for one running durable delegation,
// built from the stream data the harness already emits (narration fragments,
// tool activity, step timeline). Design goals (2026-12-12):
//
// - Cards scroll LEFT-TO-RIGHT (the user controls interaction); the message
//   column itself stays top-to-bottom.
// - Alt-row coloring: odd cards get a subtly different surface so a glance
//   separates them.
// - Each card carries a precedence ("importance") rating derived from the
//   stream data -- failures/timeouts first, active narration next, then
//   tool activity and plan steps -- and its accent color follows that
//   rating.
// - The user can hide/show individual cards (and card categories) to focus
//   on what matters for their decision.
//
// This is deliberately dependency-free (no carousel library): a scroll-snap
// flex row with prev/next buttons keeps the bundle small and the behavior
// predictable, and the card set is small (a handful of cards per delegation).
// ---------------------------------------------------------------------------

export type StreamCard = {
  id: string;
  kind: "narration" | "tools" | "steps" | "failure";
  title: string;
  // Precedence 0 = highest (shown first / most important).
  precedence: number;
  accent: string;
  lines: string[];
  // Trailing narration/tool lines get a shimmer to show liveness.
  live?: boolean;
};

const KIND_LABELS: Record<StreamCard["kind"], string> = {
  narration: "Thinking",
  tools: "Tool activity",
  steps: "Plan",
  failure: "Attention",
};

// Derive the card set from one delegation's live status. Precedence puts
// anything needing the user's attention first: failures/timeouts, then the
// live narration stream, then tool activity, then the plan timeline.
export function buildStreamCards(liveStatus: WaitingStatusData | undefined): StreamCard[] {
  if (!liveStatus) {
    return [];
  }
  const cards: StreamCard[] = [];

  const failureLines = (liveStatus.history ?? []).filter((line) =>
    /failed|TIMEOUT|stalled|Intervention required/i.test(line)
  );
  if (failureLines.length > 0) {
    cards.push({
      accent: "border-destructive/40 bg-destructive/5",
      id: "failure",
      kind: "failure",
      lines: failureLines.slice(-6).map((line) => line.replace(/^\[\d+s\]\s*/, "")),
      precedence: 0,
      title: "Needs attention",
    });
  }

  const narration = liveStatus.narration ?? [];
  if (narration.length > 0) {
    cards.push({
      accent: "border-primary/30 bg-primary/5",
      id: "narration",
      kind: "narration",
      lines: narration.slice(-8),
      live: true,
      precedence: 1,
      title: "Thinking",
    });
  }

  const activity = liveStatus.toolActivity ?? [];
  if (activity.length > 0) {
    const counts = new Map<string, number>();
    for (const call of activity) {
      counts.set(call.tool, (counts.get(call.tool) ?? 0) + 1);
    }
    const recent = activity.slice(-5).map((call) =>
      `${call.error ? "✗" : "→"} ${call.tool}${call.error ? " (failed)" : ""}`
    );
    cards.push({
      accent: "border-border/60 bg-muted/40",
      id: "tools",
      kind: "tools",
      lines: [
        ...[...counts.entries()]
          .sort((a, b) => b[1] - a[1])
          .slice(0, 4)
          .map(([tool, count]) => `${tool} ×${count}`),
        ...recent,
      ],
      live: true,
      precedence: 2,
      title: "Tool activity",
    });
  }

  const steps = liveStatus.history ?? [];
  if (steps.length > 0) {
    cards.push({
      accent: "border-border/60 bg-muted/30",
      id: "steps",
      kind: "steps",
      lines: steps.slice(-8).map((line) => line.replace(/^\[\d+s\]\s*/, "")),
      precedence: 3,
      title: "Plan progress",
    });
  }

  return cards.sort((a, b) => a.precedence - b.precedence);
}

export function DelegationStreamCards({
  chatId,
  liveStatus,
  onAbort,
}: {
  chatId: string;
  liveStatus: WaitingStatusData | undefined;
  onAbort: () => void;
}) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [hidden, setHidden] = useState<Set<string>>(new Set());

  const allCards = useMemo(() => buildStreamCards(liveStatus), [liveStatus]);
  const visibleCards = allCards.filter((card) => !hidden.has(card.id));

  // Keep the highest-precedence card in view when the card set changes (e.g.
  // a failure appears), unless the user has scrolled away recently.
  const lastScrollAtRef = useRef(0);
  useEffect(() => {
    if (visibleCards.length === 0) {
      return;
    }
    const recentlyScrolled = Date.now() - lastScrollAtRef.current < 3000;
    if (!recentlyScrolled && scrollRef.current) {
      scrollRef.current.scrollTo({ left: 0, behavior: "smooth" });
    }
  }, [allCards.length, visibleCards.length]);

  const scrollBy = (direction: 1 | -1) => {
    lastScrollAtRef.current = Date.now();
    scrollRef.current?.scrollBy({
      left: direction * (scrollRef.current.clientWidth * 0.8),
      behavior: "smooth",
    });
  };

  const toggleCard = (id: string) => {
    setHidden((current) => {
      const next = new Set(current);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  const kindIcons: Record<StreamCard["kind"], typeof ActivityIcon> = {
    failure: XCircleIcon,
    narration: BrainIcon,
    steps: CircleDashedIcon,
    tools: WrenchIcon,
  };

  return (
    <div className="flex w-full flex-col gap-1.5" data-testid="delegation-stream-cards">
      <div className="flex items-center gap-1.5">
        <button
          aria-label="Scroll cards left"
          className="rounded-md border border-border/50 p-1 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-40"
          disabled={visibleCards.length <= 1}
          onClick={() => scrollBy(-1)}
          type="button"
        >
          <ChevronLeftIcon className="size-3.5" />
        </button>
        <button
          aria-label="Scroll cards right"
          className="rounded-md border border-border/50 p-1 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-40"
          disabled={visibleCards.length <= 1}
          onClick={() => scrollBy(1)}
          type="button"
        >
          <ChevronRightIcon className="size-3.5" />
        </button>
        <span className="text-[11px] text-muted-foreground/70">
          {visibleCards.length}/{allCards.length} cards
          {hidden.size > 0 ? ` · ${hidden.size} hidden` : ""}
        </span>
        {hidden.size > 0 ? (
          <button
            className="ml-1 text-[11px] text-muted-foreground underline-offset-2 hover:underline"
            onClick={() => setHidden(new Set())}
            type="button"
          >
            show all
          </button>
        ) : null}
        <button
          className="ml-auto rounded-md border border-border/60 px-2 py-0.5 text-[11px] text-muted-foreground transition-colors hover:border-destructive/40 hover:text-destructive"
          data-testid="delegation-abort"
          onClick={onAbort}
          type="button"
        >
          Stop task
        </button>
      </div>

      {visibleCards.length === 0 ? (
        <div className="rounded-lg border border-border/50 bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
          {allCards.length > 0
            ? "All cards hidden — use “show all” to bring them back."
            : "Waiting for the first stream updates..."}
        </div>
      ) : (
        <div
          className="flex snap-x snap-mandatory gap-2 overflow-x-auto pb-1 [scrollbar-width:thin]"
          onScroll={() => {
            lastScrollAtRef.current = Date.now();
          }}
          ref={scrollRef}
        >
          {visibleCards.map((card, index) => {
            const Icon = kindIcons[card.kind];
            const altRow = index % 2 === 1;
            return (
              <div
                className={cn(
                  "w-[260px] shrink-0 snap-start rounded-lg border p-2.5",
                  card.accent,
                  altRow && "ring-1 ring-border/30"
                )}
                data-card-id={card.id}
                data-testid={`stream-card-${card.id}`}
                key={card.id}
              >
                <div className="mb-1.5 flex items-center gap-1.5">
                  <Icon className="size-3 shrink-0 text-muted-foreground" />
                  <span className="text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
                    {KIND_LABELS[card.kind]}
                  </span>
                  {card.live ? (
                    <ActivityIcon className="size-3 animate-pulse text-muted-foreground/60" />
                  ) : null}
                  <button
                    aria-label={`Hide ${card.title} card`}
                    className="ml-auto rounded p-0.5 text-muted-foreground/50 transition-colors hover:bg-muted hover:text-foreground"
                    onClick={() => toggleCard(card.id)}
                    type="button"
                  >
                    <EyeOffIcon className="size-3" />
                  </button>
                </div>
                <div className="flex flex-col gap-0.5">
                  {card.lines.map((line, lineIndex) => {
                    const isLast = lineIndex === card.lines.length - 1;
                    return isLast && card.live ? (
                      <Shimmer
                        as="span"
                        className="text-xs leading-relaxed break-words"
                        duration={1}
                        key={`${card.id}-${lineIndex}-${line.length}`}
                      >
                        {line}
                      </Shimmer>
                    ) : (
                      <span
                        className="text-xs leading-relaxed break-words text-foreground/80"
                        key={`${card.id}-${lineIndex}-${line.length}`}
                      >
                        {line}
                      </span>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {hidden.size > 0 && allCards.some((card) => hidden.has(card.id)) ? (
        <div className="flex flex-wrap gap-1">
          {allCards
            .filter((card) => hidden.has(card.id))
            .map((card) => (
              <button
                className="flex items-center gap-1 rounded-md border border-border/40 px-1.5 py-0.5 text-[11px] text-muted-foreground/70 transition-colors hover:bg-muted hover:text-foreground"
                key={card.id}
                onClick={() => toggleCard(card.id)}
                type="button"
              >
                <EyeIcon className="size-3" />
                {card.title}
              </button>
            ))}
        </div>
      ) : null}
    </div>
  );
}
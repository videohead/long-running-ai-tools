"use client";

import { Activity, ExternalLink, RefreshCw } from "lucide-react";
import { useRouter } from "next/navigation";
import { useCallback, useTransition } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { LiteLLMUsage, ServiceHealth } from "@/lib/system-health";

const statusStyle = {
  degraded:
    "border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300",
  healthy:
    "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
  unreachable: "border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-300",
};

function formatTokens(tokens: number) {
  return new Intl.NumberFormat(undefined, { notation: "compact" }).format(
    tokens
  );
}

function formatSpend(spend: number) {
  return new Intl.NumberFormat(undefined, {
    currency: "USD",
    maximumFractionDigits: 3,
    style: "currency",
  }).format(spend);
}

export function SystemHealthView({
  services,
  usage,
}: {
  services: ServiceHealth[];
  usage: LiteLLMUsage;
}) {
  const router = useRouter();
  const [isPending, startTransition] = useTransition();
  const refresh = useCallback(() => {
    startTransition(() => router.refresh());
  }, [router]);

  return (
    <main className="min-h-dvh bg-background px-5 py-8 text-foreground sm:px-8">
      <div className="mx-auto max-w-5xl">
        <header className="flex flex-col gap-4 border-b border-border/60 pb-6 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <p className="text-xs font-semibold uppercase text-muted-foreground">
              Developer toolkit
            </p>
            <h1 className="mt-2 text-3xl font-semibold">Service health</h1>
            <p className="mt-2 max-w-2xl text-sm text-muted-foreground">
              Approximate readiness from each service&apos;s existing health
              endpoint.
            </p>
          </div>
          <Button
            disabled={isPending}
            onClick={refresh}
            size="sm"
            variant="outline"
          >
            <RefreshCw className={isPending ? "animate-spin" : ""} />
            Refresh
          </Button>
        </header>

        <section className="mt-6 overflow-hidden border border-border/70 bg-card">
          <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-4 border-b border-border/60 bg-muted/30 px-4 py-3 text-xs font-semibold uppercase text-muted-foreground sm:grid-cols-[minmax(0,1fr)_9rem_7rem]">
            <span>Service</span>
            <span>Status</span>
            <span className="hidden sm:block">Latency</span>
          </div>
          {services.map((service) => (
            <div
              className="grid grid-cols-[minmax(0,1fr)_auto] gap-4 border-b border-border/50 px-4 py-4 last:border-b-0 sm:grid-cols-[minmax(0,1fr)_9rem_7rem]"
              key={service.name}
            >
              <div className="min-w-0">
                <p className="font-medium">{service.name}</p>
                <p
                  className="mt-1 truncate text-xs text-muted-foreground"
                  title={service.detail}
                >
                  {service.detail}
                </p>
              </div>
              <Badge className={statusStyle[service.status]} variant="outline">
                {service.status}
              </Badge>
              <span className="hidden self-center font-mono text-xs text-muted-foreground sm:block">
                {service.latencyMs} ms
              </span>
            </div>
          ))}
        </section>

        <section className="mt-8 border border-border/70 bg-card">
          <div className="flex flex-col gap-2 border-b border-border/60 bg-muted/30 px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <div className="flex items-center gap-2">
                <Activity className="size-4 text-muted-foreground" />
                <h2 className="font-semibold text-sm">Model activity</h2>
              </div>
              <p className="mt-1 text-xs text-muted-foreground">
                LiteLLM-authoritative usage for this chatbot key · last{" "}
                {usage.windowMinutes} minutes
              </p>
            </div>
            {usage.available ? (
              <span className="font-mono text-muted-foreground text-xs">
                {usage.sourceLatencyMs} ms source
              </span>
            ) : null}
          </div>

          {usage.available ? (
            <>
              <div className="grid grid-cols-2 border-b border-border/50 sm:grid-cols-4">
                {[
                  ["Requests", usage.platformTotals.requests.toLocaleString()],
                  ["Input", formatTokens(usage.platformTotals.promptTokens)],
                  [
                    "Output",
                    formatTokens(usage.platformTotals.completionTokens),
                  ],
                  ["Spend", formatSpend(usage.platformTotals.spend)],
                ].map(([label, value]) => (
                  <div
                    className="border-border/50 border-b px-4 py-3 even:border-l sm:border-b-0 sm:border-l"
                    key={label}
                  >
                    <p className="text-muted-foreground text-xs">{label}</p>
                    <p className="mt-1 font-mono font-semibold text-lg">
                      {value}
                    </p>
                  </div>
                ))}
              </div>

              {usage.inFlight.length > 0 ? (
                <div className="border-b border-border/50 px-4 py-3">
                  <p className="mb-2 text-xs font-semibold uppercase text-muted-foreground">
                    Active now
                  </p>
                  <div className="flex flex-wrap gap-2">
                    {usage.inFlight.map((row) => (
                      <Badge
                        key={`${row.client}-${row.model}`}
                        variant="outline"
                      >
                        {row.client} · {row.model} · {row.requests} running
                      </Badge>
                    ))}
                  </div>
                </div>
              ) : null}

              <div className="overflow-x-auto">
                <div className="min-w-[42rem]">
                  <div className="grid grid-cols-[7rem_minmax(14rem,1fr)_6rem_7rem_7rem_6rem_6rem] gap-3 border-b border-border/60 px-4 py-2 text-xs font-semibold uppercase text-muted-foreground">
                    <span>Client</span>
                    <span>Model</span>
                    <span>Requests</span>
                    <span>Input</span>
                    <span>Output</span>
                    <span>Spend</span>
                    <span>Live</span>
                  </div>
                  {usage.models.map((row) => (
                    <div
                      className="grid grid-cols-[7rem_minmax(14rem,1fr)_6rem_7rem_7rem_6rem_6rem] gap-3 border-b border-border/40 px-4 py-3 text-sm last:border-b-0"
                      key={`${row.client}-${row.model}`}
                    >
                      <span className="text-muted-foreground">
                        {row.client}
                      </span>
                      <span className="truncate font-medium" title={row.model}>
                        {row.model}
                      </span>
                      <span className="font-mono">
                        {row.requests.toLocaleString()}
                      </span>
                      <span className="font-mono">
                        {formatTokens(row.promptTokens)}
                      </span>
                      <span className="font-mono">
                        {formatTokens(row.completionTokens)}
                      </span>
                      <span className="font-mono">
                        {formatSpend(row.spend)}
                      </span>
                      <span className="font-mono">
                        {typeof row.liveTokensPerS === "number" ? (
                          <span
                            className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400"
                            title="Actively generating right now (recent output-token rate)"
                          >
                            <Activity className="size-3 animate-pulse" />
                            {row.liveTokensPerS.toFixed(0)} tok/s
                          </span>
                        ) : (
                          <span className="text-muted-foreground/50">—</span>
                        )}
                      </span>
                    </div>
                  ))}
                  {usage.models.length === 0 ? (
                    <p className="px-4 py-5 text-sm text-muted-foreground">
                      No chatbot or Agent Framework completions in this window.
                    </p>
                  ) : null}
                </div>
              </div>

              <div className="border-t border-border/50 px-4 py-3 text-xs text-muted-foreground">
                This key&apos;s LiteLLM traffic in the window:{" "}
                {formatTokens(usage.totals.totalTokens)} tokens across{" "}
                {usage.totals.requests.toLocaleString()} requests (
                {formatSpend(usage.totals.spend)}).
                {usage.truncated
                  ? " Source scan reached its row limit; totals are a lower bound."
                  : ""}
              </div>
            </>
          ) : (
            <p className="px-4 py-5 text-sm text-muted-foreground">
              LiteLLM usage is temporarily unavailable. Service readiness checks
              are unaffected.
            </p>
          )}
        </section>

        <section className="mt-8 grid gap-3 sm:grid-cols-2">
          <a
            className="flex items-center justify-between border border-border/70 bg-card px-4 py-4 hover:bg-muted/40"
            href="https://litellm.videohead.duckdns.org/ui/"
            rel="noopener noreferrer"
            target="_blank"
          >
            <span>
              <strong className="block text-sm">LiteLLM dashboard</strong>
              <span className="text-xs text-muted-foreground">
                Models, usage, spend, and routing
              </span>
            </span>
            <ExternalLink className="size-4 text-muted-foreground" />
          </a>
          <a
            className="flex items-center justify-between border border-border/70 bg-card px-4 py-4 hover:bg-muted/40"
            href="https://hatchet.videohead.duckdns.org/"
            rel="noopener noreferrer"
            target="_blank"
          >
            <span>
              <strong className="block text-sm">Hatchet dashboard</strong>
              <span className="text-xs text-muted-foreground">
                Authenticated workflow and task view
              </span>
            </span>
            <ExternalLink className="size-4 text-muted-foreground" />
          </a>
        </section>
      </div>
    </main>
  );
}

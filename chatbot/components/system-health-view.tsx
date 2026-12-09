"use client";

import { ExternalLink, RefreshCw } from "lucide-react";
import { useRouter } from "next/navigation";
import { useTransition } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { ServiceHealth } from "@/lib/system-health";

const statusStyle = {
  degraded: "border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300",
  healthy: "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
  unreachable: "border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-300",
};

export function SystemHealthView({ services }: { services: ServiceHealth[] }) {
  const router = useRouter();
  const [isPending, startTransition] = useTransition();

  return (
    <main className="min-h-dvh bg-background px-5 py-8 text-foreground sm:px-8">
      <div className="mx-auto max-w-5xl">
        <header className="flex flex-col gap-4 border-b border-border/60 pb-6 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <p className="text-xs font-semibold uppercase text-muted-foreground">Developer toolkit</p>
            <h1 className="mt-2 text-3xl font-semibold">Service health</h1>
            <p className="mt-2 max-w-2xl text-sm text-muted-foreground">
              Approximate readiness from each service&apos;s existing health endpoint.
            </p>
          </div>
          <Button
            disabled={isPending}
            onClick={() => startTransition(() => router.refresh())}
            size="sm"
            variant="outline"
          >
            <RefreshCw className={isPending ? "animate-spin" : ""} />
            Refresh
          </Button>
        </header>

        <section className="mt-6 overflow-hidden border border-border/70 bg-card">
          <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-4 border-b border-border/60 bg-muted/30 px-4 py-3 text-xs font-semibold uppercase text-muted-foreground sm:grid-cols-[minmax(0,1fr)_9rem_7rem]">
            <span>Service</span><span>Status</span><span className="hidden sm:block">Latency</span>
          </div>
          {services.map((service) => (
            <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-4 border-b border-border/50 px-4 py-4 last:border-b-0 sm:grid-cols-[minmax(0,1fr)_9rem_7rem]" key={service.name}>
              <div className="min-w-0">
                <p className="font-medium">{service.name}</p>
                <p className="mt-1 truncate text-xs text-muted-foreground" title={service.detail}>{service.detail}</p>
              </div>
              <Badge className={statusStyle[service.status]} variant="outline">{service.status}</Badge>
              <span className="hidden self-center font-mono text-xs text-muted-foreground sm:block">{service.latencyMs} ms</span>
            </div>
          ))}
        </section>

        <section className="mt-8 grid gap-3 sm:grid-cols-2">
          <a className="flex items-center justify-between border border-border/70 bg-card px-4 py-4 hover:bg-muted/40" href="https://litellm.videohead.duckdns.org/ui/" rel="noopener noreferrer" target="_blank">
            <span><strong className="block text-sm">LiteLLM dashboard</strong><span className="text-xs text-muted-foreground">Models, usage, spend, and routing</span></span>
            <ExternalLink className="size-4 text-muted-foreground" />
          </a>
          <a className="flex items-center justify-between border border-border/70 bg-card px-4 py-4 hover:bg-muted/40" href="https://hatchet.videohead.duckdns.org/" rel="noopener noreferrer" target="_blank">
            <span><strong className="block text-sm">Hatchet dashboard</strong><span className="text-xs text-muted-foreground">Authenticated workflow and task view</span></span>
            <ExternalLink className="size-4 text-muted-foreground" />
          </a>
        </section>
      </div>
    </main>
  );
}
export type ServiceHealth = {
  detail: string;
  latencyMs: number;
  name: string;
  status: "degraded" | "healthy" | "unreachable";
  url: string;
};

type ServiceProbe = {
  name: string;
  url: string;
  ready?: boolean;
};

export const systemHealthProbes: ServiceProbe[] = [
  { name: "Agent Framework", ready: true, url: "http://127.0.0.1:8000/ready" },
  { name: "Task Gateway", url: "http://127.0.0.1:8020/health" },
  { name: "Hatchet", ready: true, url: "http://127.0.0.1:18888/ready" },
  { name: "LiteLLM", url: "http://127.0.0.1:4200/health/liveliness" },
  { name: "Browser MCP", url: "http://127.0.0.1:8010/health" },
  { name: "Session Store", url: "http://127.0.0.1:8012/health" },
  { name: "Memory Service", url: "http://127.0.0.1:8003/health" },
  { name: "Authentication", url: "http://127.0.0.1:8002/health" },
];

function summarize(body: unknown): string {
  if (!body || typeof body !== "object") {
    return "Endpoint responded successfully.";
  }
  const record = body as Record<string, unknown>;
  const status = record.status ?? record.state;
  if (typeof status === "string") {
    return status;
  }
  const dependencies = record.dependencies;
  if (dependencies && typeof dependencies === "object") {
    const values = Object.values(dependencies as Record<string, unknown>);
    const failed = values.filter(
      (value) =>
        value &&
        typeof value === "object" &&
        (value as Record<string, unknown>).status !== "ok"
    ).length;
    return failed === 0
      ? "All reported dependencies are ready."
      : `${failed} reported dependencies are degraded.`;
  }
  return "Endpoint responded successfully.";
}

async function probe(service: ServiceProbe): Promise<ServiceHealth> {
  const startedAt = performance.now();
  try {
    const response = await fetch(service.url, {
      cache: "no-store",
      signal: AbortSignal.timeout(4000),
    });
    const latencyMs = Math.round(performance.now() - startedAt);
    const body = await response.json().catch(() => null);
    return {
      detail: response.ok ? summarize(body) : `HTTP ${response.status}`,
      latencyMs,
      name: service.name,
      status: response.ok ? "healthy" : "degraded",
      url: service.url,
    };
  } catch (error) {
    return {
      detail: error instanceof Error ? error.message : "Probe failed.",
      latencyMs: Math.round(performance.now() - startedAt),
      name: service.name,
      status: "unreachable",
      url: service.url,
    };
  }
}

export async function collectSystemHealth(
  services: ServiceProbe[] = systemHealthProbes
): Promise<ServiceHealth[]> {
  return Promise.all(services.map(probe));
}
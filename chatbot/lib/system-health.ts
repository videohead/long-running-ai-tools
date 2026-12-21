export type ServiceHealth = {
  detail: string;
  latencyMs: number;
  name: string;
  status: "degraded" | "healthy" | "unreachable";
  url: string;
};

export type LiteLLMUsageTotals = {
  completionTokens: number;
  promptTokens: number;
  requests: number;
  spend: number;
  totalTokens: number;
};

export type LiteLLMModelUsage = LiteLLMUsageTotals & {
  client: string;
  model: string;
  // Live output-token rate over the last few minutes, computed LiteLLM-side
  // from recent spend logs (completion tokens / actual span of startTime to
  // endTime). Present only while a model is actively generating; lets the
  // panel show "burning at N tok/s" instead of looking dead during a long
  // reasoning burn. Absent when the telemetry key is unavailable or the model
  // has produced nothing recently.
  liveTokensPerS?: number;
};

export type LiteLLMInFlight = {
  client: string;
  model: string;
  requests: number;
};

export type LiteLLMUsage = {
  available: boolean;
  generatedAt?: string;
  inFlight: LiteLLMInFlight[];
  latestCompletedAt?: string;
  models: LiteLLMModelUsage[];
  platformTotals: LiteLLMUsageTotals;
  rowsScanned: number;
  sourceLatencyMs: number;
  totals: LiteLLMUsageTotals;
  truncated: boolean;
  windowMinutes: number;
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
  const { dependencies } = record;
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

export function collectSystemHealth(
  services: ServiceProbe[] = systemHealthProbes
): Promise<ServiceHealth[]> {
  return Promise.all(services.map(probe));
}

const emptyTotals: LiteLLMUsageTotals = {
  completionTokens: 0,
  promptTokens: 0,
  requests: 0,
  spend: 0,
  totalTokens: 0,
};

// Prefer the least-privilege telemetry key (role proxy_admin_viewer: reads
// activity/spend, cannot mint models or chat) when one is configured; fall
// back to the chatbot client key otherwise. This is the same key the harness
// uses for its LiteLLM throughput observer.
function resolveUsageApiKey(): string {
  return (
    process.env.LITELLM_TELEMETRY_KEY ||
    process.env.LITELLM_API_KEY ||
    ""
  );
}

// How far back to look for in-flight generation. Short enough that a model
// actively emitting tokens shows a positive rate; long enough that a slow
// local runner's first token still counts. Mirrors the harness's
// fetch_recent_rate default window.
const LIVE_RATE_WINDOW_MS = 5 * 60_000;

type SpendLogRow = {
  completion_tokens?: number | string;
  startTime?: string;
  endTime?: string;
};

// Fetch the live output-token rate for one model from recent spend logs:
// sum completion tokens over the window and divide by the ACTUAL span from
// earliest startTime to latest endTime (not the whole window), so an idle
// tail doesn't dilute an active burst. Returns undefined when there is no
// recent activity. Same algorithm as the harness's fetch_recent_rate.
async function fetchRecentRate(
  endpoint: string,
  apiKey: string,
  model: string
): Promise<number | undefined> {
  const end = new Date();
  const start = new Date(end.getTime() - LIVE_RATE_WINDOW_MS);
  const fmt = (d: Date) => d.toISOString().replace("T", " ").slice(0, 19);
  const query = new URLSearchParams({
    end_date: fmt(end),
    model,
    page: "1",
    page_size: "200",
    start_date: fmt(start),
  });
  const response = await fetch(`${endpoint}/spend/logs/v2?${query}`, {
    cache: "no-store",
    headers: { Authorization: `Bearer ${apiKey}` },
    signal: AbortSignal.timeout(4000),
  });
  if (!response.ok) {
    return undefined;
  }
  const payload = (await response.json()) as Record<string, unknown>;
  const rows = Array.isArray(payload.data)
    ? (payload.data as SpendLogRow[])
    : [];
  if (rows.length === 0) {
    return undefined;
  }
  let completionTokens = 0;
  let earliestStart = Number.POSITIVE_INFINITY;
  let latestEnd = 0;
  for (const row of rows) {
    completionTokens += Number(row.completion_tokens) || 0;
    const startMs = row.startTime ? Date.parse(row.startTime) : Number.NaN;
    const endMs = row.endTime ? Date.parse(row.endTime) : Number.NaN;
    if (Number.isFinite(startMs)) {
      earliestStart = Math.min(earliestStart, startMs);
    }
    if (Number.isFinite(endMs)) {
      latestEnd = Math.max(latestEnd, endMs);
    }
  }
  const spanMs = latestEnd - earliestStart;
  if (
    completionTokens <= 0 ||
    !Number.isFinite(earliestStart) ||
    !Number.isFinite(latestEnd) ||
    spanMs <= 0
  ) {
    return undefined;
  }
  return completionTokens / (spanMs / 1000);
}

export async function collectLiteLLMUsage(
  minutes = 60,
  baseUrl = process.env.LITELLM_BASE_URL ?? "http://127.0.0.1:4200/v1",
  apiKey = resolveUsageApiKey()
): Promise<LiteLLMUsage> {
  try {
    if (!apiKey) {
      throw new Error("LiteLLM API key is not configured.");
    }
    const endpoint = baseUrl.replace(/\/v1\/?$/, "");
    const end = new Date();
    const start = new Date(end.getTime() - minutes * 60_000);
    const startedAt = performance.now();
    const fetchPage = async (page: number) => {
      const query = new URLSearchParams({
        end_date: end.toISOString().replace("T", " ").slice(0, 19),
        page: String(page),
        page_size: "500",
        start_date: start.toISOString().replace("T", " ").slice(0, 19),
      });
      const response = await fetch(`${endpoint}/spend/logs/v2?${query}`, {
        cache: "no-store",
        headers: { Authorization: `Bearer ${apiKey}` },
        signal: AbortSignal.timeout(5000),
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      return (await response.json()) as Record<string, unknown>;
    };
    const firstPage = await fetchPage(1);
    const totalPages = Number(firstPage.total_pages) || 1;
    const remainingPageNumbers = Array.from(
      { length: Math.min(totalPages, 4) - 1 },
      (_, index) => index + 2
    );
    const remainingPages = await Promise.all(
      remainingPageNumbers.map(fetchPage)
    );
    const rows = [firstPage, ...remainingPages].flatMap((payload) =>
      Array.isArray(payload.data)
        ? (payload.data as Record<string, unknown>[])
        : []
    );

    const aggregates = new Map<string, LiteLLMModelUsage>();
    let latestCompletedAt: string | undefined;
    for (const row of rows.slice(0, 2000)) {
      const model = String(row.model ?? "unknown");
      const metadata =
        row.metadata && typeof row.metadata === "object"
          ? (row.metadata as Record<string, unknown>)
          : {};
      const client = String(metadata.user_api_key_alias ?? "other");
      const key = `${client}\0${model}`;
      const aggregate = aggregates.get(key) ?? {
        client,
        completionTokens: 0,
        model,
        promptTokens: 0,
        requests: 0,
        spend: 0,
        totalTokens: 0,
      };
      aggregate.requests += 1;
      aggregate.promptTokens += Number(row.prompt_tokens) || 0;
      aggregate.completionTokens += Number(row.completion_tokens) || 0;
      aggregate.totalTokens += Number(row.total_tokens) || 0;
      aggregate.spend += Number(row.spend) || 0;
      aggregates.set(key, aggregate);
      const timestamp = row.endTime ?? row.startTime;
      if (
        typeof timestamp === "string" &&
        (!latestCompletedAt || timestamp > latestCompletedAt)
      ) {
        latestCompletedAt = timestamp;
      }
    }
    const modelRows = Array.from(aggregates.values()).sort(
      (left, right) => right.totalTokens - left.totalTokens
    );

    // Best-effort live burn rate per model, computed LiteLLM-side from recent
    // spend logs. Runs in parallel and never blocks the panel: a model that is
    // idle or a fetch that fails simply leaves liveTokensPerS undefined, and
    // the row renders as before. Dedup by model (a model shared across client
    // aliases reports one rate; attach it to each row for that model).
    const uniqueModels = [...new Set(modelRows.map((row) => row.model))];
    const rates = await Promise.all(
      uniqueModels.map(async (model) => {
        try {
          return await fetchRecentRate(endpoint, apiKey, model);
        } catch {
          return undefined;
        }
      })
    );
    const rateByModel = new Map<string, number>();
    uniqueModels.forEach((model, index) => {
      const rate = rates[index];
      if (typeof rate === "number" && rate > 0) {
        rateByModel.set(model, rate);
      }
    });
    for (const row of modelRows) {
      const rate = rateByModel.get(row.model);
      if (rate !== undefined) {
        row.liveTokensPerS = Math.round(rate * 10) / 10;
      }
    }

    const platformTotals = modelRows.reduce(
      (totals, row) => ({
        completionTokens: totals.completionTokens + row.completionTokens,
        promptTokens: totals.promptTokens + row.promptTokens,
        requests: totals.requests + row.requests,
        spend: totals.spend + row.spend,
        totalTokens: totals.totalTokens + row.totalTokens,
      }),
      { ...emptyTotals }
    );
    return {
      available: true,
      generatedAt: end.toISOString(),
      inFlight: [],
      latestCompletedAt,
      models: modelRows,
      platformTotals,
      rowsScanned: Math.min(rows.length, 2000),
      sourceLatencyMs: Math.round(performance.now() - startedAt),
      totals: platformTotals,
      truncated: rows.length >= 2000 || totalPages > 4,
      windowMinutes: minutes,
    };
  } catch {
    return {
      available: false,
      inFlight: [],
      models: [],
      platformTotals: emptyTotals,
      rowsScanned: 0,
      sourceLatencyMs: 0,
      totals: emptyTotals,
      truncated: false,
      windowMinutes: minutes,
    };
  }
}

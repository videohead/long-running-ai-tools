// Shared classification for upstream model-provider failures (LiteLLM,
// vLLM backends). Both the direct chat
// completion path (route.ts's stream onError) and the Agent Framework
// delegation path (delegate-agent-framework.ts) receive these failures as
// opaque, deeply nested exception strings. Without this, users see a raw
// Python exception repr with no indication of which layer actually failed,
// and no way to tell "the model backend is down" apart from "the harness
// itself is broken".
//
// Keep new patterns here (not duplicated in route.ts / delegate-agent-
// framework.ts) so both call sites classify the same failure the same way.
export function classifyUpstreamErrorMessage(msg: string): string {
  // Model unavailable / connection error with LiteLLM fallback info
  const modelGroupMatch = msg.match(
    /Received Model Group=(\S+).*?Available Model Group Fallbacks=(\S+)/s
  );
  if (modelGroupMatch) {
    const [, model, fallbacks] = modelGroupMatch;
    return fallbacks === "None"
      ? `The model "${model}" is currently unavailable and no fallback models are configured. Try selecting a different model.`
      : `The model "${model}" is unavailable. Falling back to: ${fallbacks}.`;
  }

  // LiteLLM exhausted every candidate deployment for the requested model.
  // This means the model id itself is configured correctly, but every
  // backend serving it failed its health check or was unreachable at request
  // time.
  if (msg.includes("No deployments left after routing-plugin filtering")) {
    return "LiteLLM has no healthy backend left for this model: every configured deployment is currently unreachable or unhealthy. This is an upstream infrastructure issue, not a problem with the request itself. Try again shortly or choose a different model.";
  }

  // Low-level network failures reaching a specific backend host (vLLM
  // runner, etc.), as opposed to LiteLLM's own
  // higher-level "Connection error" wrapper handled below.
  if (
    msg.includes("Connect call failed") ||
    msg.includes("ECONNREFUSED") ||
    msg.includes("Connection refused") ||
    msg.includes("ENETUNREACH") ||
    msg.includes("EHOSTUNREACH")
  ) {
    return "A model backend's network connection failed: the host serving it appears to be down or unreachable. This is an upstream infrastructure issue, not a problem with the request itself. Try again shortly or choose a different model.";
  }

  // LiteLLM internal / connection errors
  if (msg.includes("Connection error") || msg.includes("ConnectionError")) {
    return "The model backend is unreachable. It may be loading or temporarily down. Try again in a moment or choose a different model.";
  }
  if (msg.includes("RateLimitError") || msg.includes("rate_limit")) {
    return "The model provider is rate-limiting requests. Please wait a moment and try again.";
  }
  if (msg.includes("AuthenticationError") || msg.includes("Unauthorized")) {
    return "Authentication with the model provider failed. This is a server configuration issue.";
  }
  if (msg.includes("timeout") || msg.includes("Timeout")) {
    return "The request timed out waiting for the model to respond. Try a shorter prompt or a different model.";
  }
  if (msg.includes("context_length_exceeded") || msg.includes("max_tokens")) {
    return "The conversation is too long for this model's context window. Start a new chat or use a model with a larger context.";
  }

  // MCP / tool errors
  if (msg.includes("MCP") || msg.includes("mcp")) {
    return "A tool call failed through the MCP gateway. The tool server may be temporarily unavailable.";
  }

  // Agent Framework / harness errors. Checked last among the "known
  // component" branches so a more specific upstream cause (e.g. the router
  // exhaustion or connection failures above) is never masked just because
  // the message also happens to mention "Agent Framework".
  if (msg.includes("Agent Framework") || msg.includes("agent_framework")) {
    return "The Agent Framework harness encountered an error. It may be unavailable or the backing model may be down.";
  }

  // Truncate long messages to something readable
  if (msg.length > 200) {
    return `An error occurred: ${msg.slice(0, 180)}\u2026`;
  }

  return `An error occurred: ${msg}`;
}

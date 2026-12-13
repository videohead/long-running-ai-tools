// Shared harness base URL. Kept in its own module so server routes (e.g. the
// abort control) can reference it without importing the full delegation tool
// module (undici agents, AI SDK tool factory) into their bundle.
export const AGENT_FRAMEWORK_URL =
  process.env.AGENT_FRAMEWORK_URL ?? "http://agent-framework:8000";
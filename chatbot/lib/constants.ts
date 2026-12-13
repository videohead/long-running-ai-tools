import { generateDummyPassword } from "./db/utils";

export const isProductionEnvironment = process.env.NODE_ENV === "production";
export const isDevelopmentEnvironment = process.env.NODE_ENV === "development";
export const isTestEnvironment = Boolean(
  process.env.PLAYWRIGHT_TEST_BASE_URL ||
    process.env.PLAYWRIGHT ||
    process.env.CI_PLAYWRIGHT
);

export const DUMMY_PASSWORD = generateDummyPassword();

// Empty-chat suggestion chips. These teach the product's two core affordances
// (project taxonomy tags and durable execution) instead of generic demo
// prompts, so they match the greeting's framing. Keep in sync with
// components/chat/greeting.tsx and agent-framework-service's PROJECT_PROFILES.
export const suggestions = [
  "@worldgraphstudio review the documentation and summarize the architecture",
  "/durable refactor the audio pipeline with validation",
  "@morphazoid explain how the AudioWorklet DSP graph is structured",
  "What can the Agent Framework harness do for me?",
];

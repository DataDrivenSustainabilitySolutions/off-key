import { defineConfig, devices } from "@playwright/test";
import { env } from "node:process";
import { fileURLToPath } from "node:url";

const isCI = Boolean(env.CI);
const chromiumChannel =
  env.PLAYWRIGHT_CHROMIUM_CHANNEL === "chrome" ? "chrome" : undefined;
// Outside outputDir: every invocation empties test-results, and the pipeline lane
// reuses the session that an earlier invocation saved.
const authStateFile = env.PLAYWRIGHT_AUTH_STATE_FILE ?? fileURLToPath(
  new URL("./playwright/.auth/user.json", import.meta.url)
);
const chromiumUse = {
  ...devices["Desktop Chrome"],
  ...(chromiumChannel ? { channel: chromiumChannel } : {}),
};

const SETUP_FILES = /.*\.setup\.ts/;
const SYSTEM_SPECS = /system-workspace\.spec\.ts/;
// Route-mocked journeys that need only the frontend.
const MOCKED_SPECS = /(details-echarts|tandem-charts|forecast-evidence|monitor-views|multivariate-attributions|catalogue-layout|chat|branding|login|graph-composer)\.spec\.ts/;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  forbidOnly: isCI,
  failOnFlakyTests: isCI,
  retries: isCI ? 1 : 0,
  workers: 1,
  timeout: 180_000,
  expect: {
    timeout: 30_000,
  },
  outputDir: "test-results",
  reporter: [
    ["list"],
    ["html", { open: "never", outputFolder: "playwright-report" }],
  ],
  use: {
    baseURL: env.PLAYWRIGHT_BASE_URL ?? "http://localhost:5173",
    headless: true,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: isCI ? "off" : "retain-on-failure",
  },
  projects: [
    {
      name: "auth-setup",
      testMatch: /auth\.setup\.ts/,
      use: chromiumUse,
    },
    {
      name: "chromium",
      testIgnore: [SETUP_FILES, SYSTEM_SPECS, MOCKED_SPECS],
      use: {
        ...chromiumUse,
        storageState: authStateFile,
      },
      dependencies: env.PLAYWRIGHT_REUSE_AUTH === "1" ? [] : ["auth-setup"],
    },
    {
      name: "mocked-ui",
      testMatch: MOCKED_SPECS,
      fullyParallel: true,
      use: { ...chromiumUse, storageState: { cookies: [], origins: [] } },
    },
    {
      name: "system-workspace",
      testMatch: SYSTEM_SPECS,
      use: { ...chromiumUse, storageState: authStateFile },
      // Keep mutations of the shared fixture catalogue sequential.
      dependencies: ["chromium"],
    },
  ],
});

import { defineConfig } from "@playwright/test";

// Smoke tests run against a running stack (backend with MOCK_HRMS=true + this frontend).
// BASE_URL defaults to the local dev port. They use the installed Chrome, so no browser download is needed.
export default defineConfig({
  testDir: "./tests",
  timeout: 30_000,
  retries: 0,
  use: {
    baseURL: process.env.BASE_URL || "http://localhost:4000",
    channel: process.env.PW_CHANNEL || "chrome",
    headless: true,
    permissions: ["microphone"],
    launchOptions: { args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"] },
  },
  reporter: [["list"]],
});

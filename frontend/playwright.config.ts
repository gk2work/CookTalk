import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "tests/browser",
  workers: 1,
  timeout: 110_000,
  use: {
    baseURL: process.env.CHEFTALK_BROWSER_URL || "http://127.0.0.1:8000",
    launchOptions: {
      executablePath: process.env.CHEFTALK_CHROME,
      args: ["--autoplay-policy=no-user-gesture-required"],
    },
  },
});

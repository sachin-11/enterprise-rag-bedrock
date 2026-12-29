import { defineConfig } from "@playwright/test";

const PORT = 3210;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  reporter: "list",
  use: { baseURL: `http://localhost:${PORT}`, channel: "chrome" },
  // A production build: development mode doesn't prefetch or cache routes the same way.
  webServer: {
    command: `npm run build && npx next start -p ${PORT}`,
    env: { NEXT_PUBLIC_API_URL: "http://api.test" }, // answered by the tests, see e2e/chat.spec.ts
    url: `http://localhost:${PORT}/login`,
    timeout: 180_000,
  },
});

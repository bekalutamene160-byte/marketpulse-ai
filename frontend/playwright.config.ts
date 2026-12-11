/**
 * Playwright config for the browser walkthrough (v8.2: the manual demo as a
 * machine-checked release gate — frontend/e2e/walkthrough.spec.ts).
 *
 * There is deliberately NO webServer here. The walkthrough needs the WHOLE demo
 * stack at once — API :8000, worker, demo store :8901, Vite dev server :5173 —
 * which start_demo.cmd opens for local runs and the "e2e" job in
 * .github/workflows/ci.yml starts for pipelines. Auto-starting a partial stack
 * would turn a misconfigured demo into confusing timeouts instead of a clear
 * "is the backend running?" error, so the gate refuses to guess.
 *
 * One-time setup on a fresh machine (installing the devDependency does NOT
 * download browsers):
 *   npx playwright install chromium
 * Then, with the demo stack running:  npm run e2e   (or  npm run e2e:ui)
 */
import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "e2e",
  // The walkthrough is ONE sequential, stateful story — each step feeds the
  // next (category → store → webhook → import → sync → price changes) — so no
  // parallelism, one worker, and a retry of the whole story on a flaky run.
  fullyParallel: false,
  workers: 1,
  retries: 1,
  reporter: "list",
  // The gate waits on real async work (worker outbox polling, signed webhook
  // deliveries, reconcile runs) — a generous per-test budget beats flaky
  // mid-step timeouts; the waits themselves use reload-and-retry helpers.
  timeout: 240_000,
  expect: { timeout: 30_000 },
  use: {
    // The Vite dev server proxies /api/v1 to the API on 8000 (vite.config.ts),
    // so the browser sees ONE origin and the HttpOnly session cookie just
    // works (blueprint 19.2) — exactly the shape the walkthrough documents.
    baseURL: "http://localhost:5173",
    trace: "on-first-retry",
  },
});

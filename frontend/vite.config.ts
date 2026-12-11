/// <reference types="vitest/config" />
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // v8.2: vendor chunking. With lazy routes above, the first open now ships
  // the shell + one page instead of the whole app; these chunks keep the big
  // libraries (recharts, framer-motion) cached across route changes instead
  // of re-downloaded with every deploy.
  build: {
    rolldownOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes("node_modules")) return undefined;
          if (id.includes("recharts") || id.includes("d3-")) return "vendor-charts";
          if (id.includes("framer-motion")) return "vendor-motion";
          if (
            id.includes("/react/") ||
            id.includes("/react-dom/") ||
            id.includes("react-router") ||
            id.includes("@tanstack/react-query") ||
            id.includes("scheduler")
          ) {
            return "vendor-react";
          }
          return undefined;
        },
      },
    },
  },
  server: {
    port: 5173,
    strictPort: true,
    // The dev proxy makes the browser see ONE origin (localhost:5173), so the
    // HttpOnly session cookie (SameSite=Lax) works without CORS or HTTPS games —
    // the same shape as the production reverse proxy (blueprint 19.2).
    proxy: {
      "/api": {
        target: process.env["VITE_API_BASE_URL"] ?? "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: false,
    // Vitest owns the component/unit tests under src/ only. The e2e/
    // directory is the Playwright browser walkthrough (playwright.config.ts),
    // whose *.spec.ts files vitest must never try to execute.
    include: ["src/**/*.test.{ts,tsx}"],
    // Machine-independence hotfix: pin the test timezone so date assertions
    // never depend on the developer's local TZ (the v9.7.3 installer gate
    // failed on a UTC+3 Windows box), and raise the 5s default timeout — the
    // AppShell keyboard test needs ~7s on slower Windows laptops (jsdom is
    // re-created per file and npm ci took 7 minutes on that box).
    env: { TZ: "UTC" },
    testTimeout: 20_000,
    hookTimeout: 15_000,
    // The first full run on a low-RAM Windows laptop lost 3 test files to
    // worker STARTUP timeouts ("Timeout waiting for worker to respond") -
    // twenty concurrent node+jsdom processes starved the box before they
    // could answer the pool. Cap the worker count (the vitest 5 replacement
    // for the retired poolOptions.forks.maxForks) so startup is staggered
    // and memory stays bounded on any machine.
    maxWorkers: 2,
  },
});

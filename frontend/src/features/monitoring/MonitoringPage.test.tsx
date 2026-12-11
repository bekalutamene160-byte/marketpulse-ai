/**
 * Monitoring center tests (Phase 13, §13.9): the honest platform-health
 * stats, today's usage summary, workflow runs with step detail and the admin
 * replay control (failed runs only), and the audit history with its
 * action-prefix filter. The API layer is stubbed at the fetch boundary with
 * a tiny STATEFUL mock (same pattern as the other pages).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { MonitoringPage } from "./MonitoringPage";

const OVERVIEW = {
  generated_at: "2026-11-26T09:00:00Z",
  pending_outbox: 2,
  failed_outbox: 0,
  runs_by_status: { queued: 1, running: 0, succeeded: 5, failed: 1, cancelled: 0 },
  due_sources: 1,
  sources_total: 4,
  sources_never_synced: 1,
  sources_failing: 1,
  sources_stale: 0,
  leases: [
    { name: "outbox_dispatcher", owner: "worker-1", lease_until: "2026-11-26T09:05:00Z", fresh: true },
  ],
};

const USAGE = {
  generated_at: "2026-11-26T09:00:00Z",
  agent_runs_today: 3,
  workflow_runs_today: 6,
  web_collections_today: 4,
  reports_today: 1,
  analyst_daily_quota: null,
  analyst_quota_remaining: null,
};

const FAILED_RUN = {
  id: "w-9",
  run_kind: "web.collect",
  status: "failed",
  attempts: 3,
  max_attempts: 3,
  error_code: "WEB_FETCH_TIMEOUT",
  error_message: "The website did not answer in time.",
  queued_at: "2026-11-26T08:00:00Z",
  started_at: "2026-11-26T08:00:01Z",
  finished_at: "2026-11-26T08:00:31Z",
};

const OK_RUN = {
  id: "w-8",
  run_kind: "web.collect",
  status: "succeeded",
  attempts: 1,
  max_attempts: 3,
  error_code: null,
  error_message: null,
  queued_at: "2026-11-26T07:00:00Z",
  started_at: "2026-11-26T07:00:01Z",
  finished_at: "2026-11-26T07:00:20Z",
};

const RUN_DETAIL = {
  run: FAILED_RUN,
  steps: [
    {
      step_index: 0,
      step_name: "fetch_page",
      status: "succeeded",
      attempts: 1,
      error_code: null,
      error_message: null,
    },
    {
      step_index: 1,
      step_name: "parse_catalogue",
      status: "failed",
      attempts: 3,
      error_code: "WEB_FETCH_TIMEOUT",
      error_message: "The website did not answer in time.",
    },
  ],
};

const AUDIT = [
  {
    id: "a-1",
    actor_user_id: "11111111-1111-1111-1111-111111111111",
    action: "report.generated",
    entity_type: "report",
    entity_id: "r-1",
    occurred_at: "2026-11-26T08:30:00Z",
  },
];

type FetchHandler = (input: RequestInfo, init?: RequestInit) => Response | Promise<Response>;
let fetchHandler: FetchHandler = () => new Response("{}", { status: 404 });

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <MonitoringPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  fetchHandler = () => jsonResponse({}, 404);
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo, init?: RequestInit) => fetchHandler(input, init)),
  );
});

describe("MonitoringPage", () => {
  it("shows the honest platform health and today's usage", async () => {
    fetchHandler = (input) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/ops/overview")) return jsonResponse(OVERVIEW);
      if (url.endsWith("/api/v1/usage/summary")) return jsonResponse(USAGE);
      if (url.includes("/api/v1/workflows")) return jsonResponse([FAILED_RUN, OK_RUN]);
      if (url.includes("/api/v1/audit-events")) return jsonResponse(AUDIT);
      return jsonResponse({}, 404);
    };
    renderPage();
    expect(await screen.findByText("Live")).toBeTruthy(); // worker lease fresh
    expect(screen.getByText("Pending outbox")).toBeTruthy();
    expect(screen.getByText("Failing sources")).toBeTruthy();
    expect(screen.getByText("Analyst quota left")).toBeTruthy();
    expect(screen.getByText("Unlimited")).toBeTruthy(); // no quota configured
    expect(screen.getByText("WEB_FETCH_TIMEOUT")).toBeTruthy(); // failures are visible
  });

  it("expands run steps and replays only failed runs", async () => {
    const replays: string[] = [];
    fetchHandler = (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      const method = init?.method ?? "GET";
      if (url.endsWith("/workflows/w-9/replay") && method === "POST") {
        replays.push(url);
        return jsonResponse({ workflow_run_id: "w-10", status: "queued", duplicate: false }, 202);
      }
      if (url.endsWith("/workflows/w-9")) return jsonResponse(RUN_DETAIL);
      if (url.includes("/api/v1/workflows?")) return jsonResponse([FAILED_RUN, OK_RUN]);
      if (url.endsWith("/api/v1/ops/overview")) return jsonResponse(OVERVIEW);
      if (url.endsWith("/api/v1/usage/summary")) return jsonResponse(USAGE);
      if (url.includes("/api/v1/audit-events")) return jsonResponse(AUDIT);
      return jsonResponse({}, 404);
    };
    renderPage();
    const runToggles = await screen.findAllByText(/web\.collect/);
    await userEvent.click(runToggles[0] as HTMLElement);
    expect(await screen.findByText("parse_catalogue")).toBeTruthy();
    // only the FAILED run offers replay
    const replayButtons = screen.getAllByRole("button", { name: "Replay" });
    expect(replayButtons.length).toBe(1);
    await userEvent.click(replayButtons[0] as HTMLElement);
    await waitFor(() => {
      expect(replays.length).toBe(1);
    });
    expect(replays[0]?.endsWith("/workflows/w-9/replay")).toBe(true);
  });

  it("filters the audit history by action prefix", async () => {
    const requested: string[] = [];
    fetchHandler = (input) => {
      const url = typeof input === "string" ? input : input.url;
      requested.push(url);
      if (url.includes("/api/v1/audit-events")) return jsonResponse(AUDIT);
      if (url.endsWith("/api/v1/ops/overview")) return jsonResponse(OVERVIEW);
      if (url.endsWith("/api/v1/usage/summary")) return jsonResponse(USAGE);
      if (url.includes("/api/v1/workflows")) return jsonResponse([]);
      return jsonResponse({}, 404);
    };
    renderPage();
    expect(await screen.findByText("report.generated")).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Filter audit events by action prefix"), "report.");
    await waitFor(() => {
      expect(requested.some((url) => url.includes("action_prefix=report."))).toBe(true);
    });
  });
});

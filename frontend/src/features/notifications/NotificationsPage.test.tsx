/**
 * Notifications page tests (Phase 9, blueprint §12.5): the center over the
 * real API client — the unread badge, the severity restraint, the read /
 * acknowledge / resolve transitions, expandable evidence with the labelled
 * suggestion, and the FR-082 panels. API stubbed at the module boundary with
 * a tiny STATEFUL mock (same pattern as the other pages).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { NotificationsPage } from "./NotificationsPage";
import { ApiError, type AlertRow, type AlertRuleRow, type PrefsRow } from "../../lib/api";

const ALERT: AlertRow = {
  id: "a-1",
  rule_type: "source_health",
  severity: "high",
  entity_type: "source",
  entity_id: "s-1",
  title: "Collection failed for NexaTech",
  summary:
    "The website collection for NexaTech failed (WEB_FETCH_TIMEOUT). This is a source problem, NOT a market change.",
  evidence: {
    source_name: "NexaTech",
    error_code: "WEB_FETCH_TIMEOUT",
    freshness: "failed",
    why_fired: "the website collection failed; this is a SOURCE issue",
    suggestion: "Suggestion: check the source's site and capability report.",
  },
  dedupe_key: "source_health:s-1:r-1",
  status: "unread",
  created_at: "2026-11-25T12:00:00Z",
  read_at: null,
  acknowledged_at: null,
  resolved_at: null,
};

const RULES: AlertRuleRow[] = [
  {
    id: "r-1",
    rule_type: "price_change",
    severity: "medium",
    threshold_pct: "5.00",
    cooldown_minutes: 60,
    enabled: true,
  },
];

const PREFS: PrefsRow = {
  email_enabled: false,
  quiet_start: null,
  quiet_end: null,
  minimum_severity: "low",
  muted_rule_types: [],
};

const state = { alert: ALERT, prefs: PREFS };

vi.mock("../../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../../lib/api")>("../../lib/api");
  return {
    ...actual,
    notificationsApi: {
      list: vi.fn(() => Promise.resolve([state.alert])),
      unreadCount: vi.fn(() =>
        Promise.resolve({ unread: state.alert.status === "unread" ? 1 : 0 }),
      ),
      markRead: vi.fn((alertId: string) => {
        if (alertId !== ALERT.id) {
          throw new ApiError("ALERT_NOT_FOUND", "The notification does not exist.", 404, "r1");
        }
        state.alert = { ...state.alert, status: "read" };
        return Promise.resolve(state.alert);
      }),
      acknowledge: vi.fn(() => {
        state.alert = { ...state.alert, status: "acknowledged" };
        return Promise.resolve(state.alert);
      }),
      resolve: vi.fn(() => {
        state.alert = { ...state.alert, status: "resolved" };
        return Promise.resolve(state.alert);
      }),
      rules: vi.fn(() => Promise.resolve(RULES)),
      updateRule: vi.fn((ruleId: string) => {
        if (ruleId !== "r-1") {
          throw new ApiError("ALERT_RULE_NOT_FOUND", "The rule does not exist.", 404, "r1");
        }
        return Promise.resolve(RULES[0]);
      }),
      preferences: vi.fn(() => Promise.resolve(state.prefs)),
      updatePreferences: vi.fn((changes: Partial<PrefsRow>) => {
        state.prefs = { ...state.prefs, ...changes };
        return Promise.resolve(state.prefs);
      }),
      deliverPending: vi.fn(() => Promise.resolve({ sent: 0, skipped: 0, failed: 0, pending_seen: 0 })),
    },
  };
});

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <NotificationsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  state.alert = ALERT;
  state.prefs = PREFS;
  vi.clearAllMocks();
});

describe("NotificationsPage", () => {
  it("shows the unread badge, the restrained severity, and the failure honesty", async () => {
    renderPage();
    // The page header renders "<n> unread notifications need attention."
    expect(await screen.findByText("1 unread notifications need attention.")).toBeInTheDocument();
    expect(screen.getByText("high", { selector: "span" })).toBeInTheDocument();
    expect(screen.getByText(/NOT a market change/)).toBeInTheDocument();
    expect(screen.getByText("● unread")).toBeInTheDocument();
  });

  it("expands the evidence and moves through read → acknowledge → resolve", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByText("Collection failed for NexaTech"));
    expect(screen.getByText("error code")).toBeInTheDocument(); // evidence label
    expect(screen.getByText("WEB_FETCH_TIMEOUT")).toBeInTheDocument();
    expect(screen.getByText(/Suggestion: check the source/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Mark read" }));
    await waitFor(() => {
      // read clears the unread marker and the Mark-read button
      expect(screen.queryByRole("button", { name: "Mark read" })).toBeNull();
      expect(screen.queryByText("● unread")).toBeNull();
    });
    await user.click(screen.getByRole("button", { name: "Acknowledge" }));
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Acknowledge" })).toBeNull();
    });
    await user.click(screen.getByRole("button", { name: "Resolve" }));
    await waitFor(() => {
      // the card's resolved label, not the filter's option
      expect(screen.getByText("resolved", { selector: "span" })).toBeInTheDocument();
    });
    expect(screen.queryByRole("button", { name: "Resolve" })).toBeNull(); // terminal
  });

  it("toggles the email preference (FR-082)", async () => {
    const user = userEvent.setup();
    renderPage();
    const toggle = await screen.findByRole("checkbox", { name: /Email me/ });
    expect(toggle).not.toBeChecked();
    await user.click(toggle);
    await waitFor(() => {
      expect(screen.getByRole("checkbox", { name: /Email me/ })).toBeChecked();
    });
  });
});

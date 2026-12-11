/**
 * Competitors page tests (Phase 7): the honesty contract over the real API
 * client — manual add (verified, never monitored), discovery candidates that
 * stay unmonitored until approved, verify/approve/reject actions, and the
 * duplicate-URL refusal shown to the owner. The API layer is stubbed at the
 * module boundary with a tiny STATEFUL mock so mutations are observable
 * through refetches (same pattern as the other pages).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { CompetitorsPage } from "./CompetitorsPage";
import { ApiError, type Competitor } from "../../lib/api";

const CATEGORIES = [
  {
    id: "cat-1",
    slug: "laptops",
    display_name: "Laptops",
    schema_version: 1,
    attributes_schema: { required: [], properties: {} },
    comparison_profile: {},
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  },
];

function makeCompetitor(overrides: Partial<Competitor> = {}): Competitor {
  return {
    id: "comp-1",
    organization_id: "org-1",
    name: "NexaTech",
    canonical_url: "https://nexatech.example.com",
    market: "Addis Ababa",
    notes: null,
    lifecycle: "verified",
    classification: "potential",
    origin: "manual",
    verification: { source: "manual", asserted_by_owner: true },
    verified_at: "2026-11-23T12:00:00Z",
    decided_at: null,
    discovered_at: null,
    discovery_request_id: null,
    discovery_evidence: null,
    unresolved_questions: [],
    created_at: "2026-11-23T12:00:00Z",
    updated_at: "2026-11-23T12:00:00Z",
    ...overrides,
  };
}

const state: { competitors: Competitor[] } = { competitors: [] };

vi.mock("../../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../../lib/api")>("../../lib/api");
  return {
    ...actual,
    catalogueApi: { categories: vi.fn(() => CATEGORIES) },
    competitorsApi: {
      list: vi.fn((params?: { lifecycle?: string }) =>
        state.competitors.filter((c) =>
          params?.lifecycle ? c.lifecycle === params.lifecycle : true,
        ),
      ),
      add: vi.fn((input: { name: string; canonical_url: string | null }) => {
        const duplicate = input.canonical_url !== null &&
          state.competitors.some((c) => c.canonical_url === input.canonical_url);
        if (duplicate) {
          throw new ApiError(
            "COMPETITOR_DUPLICATE_URL",
            "A competitor with this website already exists.",
            409,
            "req-dup",
          );
        }
        const created = makeCompetitor({
          id: "comp-".concat(String(state.competitors.length + 1)),
          name: input.name,
          canonical_url: input.canonical_url,
        });
        state.competitors = [created, ...state.competitors];
        return created;
      }),
      verify: vi.fn((id: string) => {
        state.competitors = state.competitors.map((c) =>
          c.id === id ? { ...c, lifecycle: "verified" } : c,
        );
        const next = state.competitors.find((c) => c.id === id);
        if (!next) throw new Error("seeded competitor vanished");
        return next;
      }),
      approve: vi.fn((id: string) => {
        state.competitors = state.competitors.map((c) =>
          c.id === id ? { ...c, lifecycle: "monitored" } : c,
        );
        const next = state.competitors.find((c) => c.id === id);
        if (!next) throw new Error("seeded competitor vanished");
        return next;
      }),
      reject: vi.fn((id: string) => {
        state.competitors = state.competitors.map((c) =>
          c.id === id ? { ...c, lifecycle: "rejected" } : c,
        );
        const next = state.competitors.find((c) => c.id === id);
        if (!next) throw new Error("seeded competitor vanished");
        return next;
      }),
      pause: vi.fn(),
      resume: vi.fn(),
      remove: vi.fn((id: string) => {
        state.competitors = state.competitors.filter((c) => c.id !== id);
        return Promise.resolve();
      }),
      setCoverage: vi.fn(),
      updateSchedule: vi.fn(),
      profile: vi.fn((id: string) => ({
        competitor:
          state.competitors.find((c) => c.id === id) ??
          makeCompetitor({ id, name: "unknown" }),
        coverage: [],
        source: null,
      })),
    },
    discoveryApi: {
      request: vi.fn(async () => {
        await Promise.resolve();
        const candidate = makeCompetitor({
          id: "comp-disc-1",
          name: "Discovered Store",
          lifecycle: "verified",
          origin: "discovery",
        });
        state.competitors = [candidate, ...state.competitors];
        return {
          request: {
            id: "req-1",
            organization_id: "org-1",
            entry_path: "question",
            market: null,
            business_type: null,
            category_slugs: [],
            query: "find retailers",
            status: "owner_review",
            provider: "fake-search",
            error_code: null,
            error_message: null,
            candidates_found: 1,
            created_at: "2026-11-23T12:00:00Z",
            updated_at: "2026-11-23T12:00:00Z",
          },
          candidates: [candidate],
        };
      }),
      get: vi.fn(),
    },
  };
});

async function clickFirst(
  user: ReturnType<typeof userEvent.setup>,
  name: string,
): Promise<void> {
  const buttons = screen.getAllByRole("button", { name });
  const target = buttons[0];
  if (!target) throw new Error(`no ${name} button`);
  await user.click(target);
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <CompetitorsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  state.competitors = [];
  vi.clearAllMocks();
});

describe("CompetitorsPage", () => {
  it("shows the empty state", async () => {
    renderPage();
    expect(await screen.findByText(/No competitors yet\. Use discovery or add one manually/)).toBeInTheDocument();
    expect(screen.getByText("Competitor coverage assessment")).toBeInTheDocument();
  });

  it("adds a competitor manually: verified, never monitored", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByText("Add a competitor manually"));
    await user.type(screen.getByLabelText("Competitor name"), "NexaTech");
    await user.type(screen.getByLabelText("Competitor website"), "https://nexatech.example.com");
    await user.click(screen.getByRole("button", { name: "Add business" }));
    // the row renders in BOTH the queue and the all-list
    const labels = await screen.findAllByText("verified — awaiting decision");
    expect(labels.length).toBeGreaterThanOrEqual(1);
  });

  it("shows the duplicate-URL refusal to the owner", async () => {
    state.competitors = [makeCompetitor({ id: "comp-0", canonical_url: "https://nexa.example.com" })];
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByText("Add a competitor manually"));
    await user.type(screen.getByLabelText("Competitor name"), "Nexa Again");
    await user.type(screen.getByLabelText("Competitor website"), "https://nexa.example.com");
    await user.click(screen.getByRole("button", { name: "Add business" }));
    expect(
      await screen.findByRole("alert"),
    ).toHaveTextContent("A competitor with this website already exists.");
  });

  it("can delete an individual competitor directly from its row", async () => {
    state.competitors = [makeCompetitor({ id: "comp-delete", name: "Remove Me" })];
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    renderPage();
    await screen.findAllByText("Remove Me");
    const deleteButtons = await screen.findAllByRole("button", { name: "Delete competitor Remove Me" });
    const firstDelete = deleteButtons[0];
    if (firstDelete === undefined) throw new Error("expected a delete button");
    await user.click(firstDelete);
    await waitFor(() => { expect(state.competitors.some((c) => c.id === "comp-delete")).toBe(false); });
    confirmSpy.mockRestore();
  });

  it("runs discovery and lands candidates unmonitored in the queue", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByText("Discover competitors"));
    await user.type(
      screen.getByLabelText("Competitor discovery query"),
      "Find electronics retailers in Addis Ababa",
    );
    await user.click(screen.getByRole("button", { name: "Run discovery" }));
    expect(
      await screen.findByText(
        "1 candidate(s) found — review and approve them in the approval queue below; nothing is monitored until you approve it.",
      ),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getAllByText("Discovered Store").length).toBeGreaterThanOrEqual(1);
    });
    expect(
      (await screen.findAllByText("verified — awaiting decision")).length,
    ).toBeGreaterThanOrEqual(1);
  });

  it("verifies then approves a candidate into monitored", async () => {
    state.competitors = [makeCompetitor({ id: "comp-9", lifecycle: "candidate", verification: null })];
    const user = userEvent.setup();
    renderPage();
    await screen.findAllByText("candidate — needs verification"); // the queue resolved
    await clickFirst(user, "Verify");
    await screen.findAllByText("verified — awaiting decision");
    await clickFirst(user, "Approve");
    const monitored = await screen.findAllByText("monitored", {}, { timeout: 3000 });
    expect(monitored.length).toBeGreaterThanOrEqual(1);
  });

  it("rejects a candidate, which leaves the queue", async () => {
    state.competitors = [makeCompetitor({ id: "comp-9" })];
    const user = userEvent.setup();
    renderPage();
    await screen.findAllByText("verified — awaiting decision"); // the queue resolved
    await clickFirst(user, "Reject");
    const rejected = await screen.findAllByText("rejected", {}, { timeout: 3000 });
    expect(rejected.length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("verified — awaiting decision")).toBeNull();
  });
});

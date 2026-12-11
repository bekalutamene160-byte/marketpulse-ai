/**
 * Opportunities page tests (Phase 11, blueprint §10.5 + §13.7): score and
 * confidence SEPARATE, the factor breakdown with weights and visible missing
 * reasons, supporting vs contradicting evidence, review controls, and the
 * honest refresh notice. Stateful mock at the module boundary.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { OpportunitiesPage } from "./OpportunitiesPage";
import { type EvidenceRow, type OpportunityRow } from "../../lib/api";

const BREAKDOWN = [
  { key: "local_gap", value: 0.8, weight: 0.25, available: true, missing_reason: null, input_summary: "1 own product(s) in category" },
  { key: "feedback_unmet_need", value: 0.3, weight: 0.3, available: true, missing_reason: null, input_summary: "1 negative theme(s), 6 item(s)" },
  { key: "trend_momentum", value: 0.715, weight: 0.2, available: true, missing_reason: null, input_summary: "trend 'ultrabook laptops' at 71.5/100" },
  { key: "maturity_availability", value: 0, weight: 0.1, available: false, missing_reason: "availability evidence requires a connected source (not configured in this release)", input_summary: "no availability data" },
  { key: "business_fit", value: 0.8, weight: 0.1, available: true, missing_reason: null, input_summary: "owner-set fit 0.80" },
  { key: "price_position", value: 0, weight: 0.05, available: false, missing_reason: "requires comparable prices AND margin/cost data (absent in this release)", input_summary: "no margin/cost data" },
];

const CANDIDATE: OpportunityRow = {
  id: "opp-1",
  category_slug: "laptops",
  display_name: "Laptops",
  score: 66.2,
  confidence: 0.79,
  status: "new",
  score_version: 1,
  factor_breakdown: BREAKDOWN,
  why: "Category 'Laptops' flagged by the engine because:\n- local assortment gap: 1 own product(s) in category\n- customer complaints cluster here: battery life (6)\n- global trend signal 'ultrabook laptops' at 71.5/100 relative interest (not sales)",
  assumptions: "- maturity_availability: availability evidence requires a connected source (not configured in this release)\n- price_position: requires comparable prices AND margin/cost data (absent in this release)",
  limitations:
    "The score is a weighted opinion over limited evidence, not a forecast. No profitability is claimed anywhere: margin/cost data is absent in this release.",
  validate_next: "Check supplier availability and pricing for 'Laptops' before trusting the search-interest signal — interest is not demand.",
  owner_notes: null,
  created_at: "2026-11-25T12:00:00Z",
  updated_at: "2026-11-25T12:00:00Z",
};

const EVIDENCE: EvidenceRow[] = [
  { id: "e1", kind: "supporting", source_type: "local_gap", ref: {}, summary: "1 own product(s) in category" },
  { id: "e2", kind: "supporting", source_type: "feedback_theme", ref: {}, summary: "negative theme 'battery life' with 6 item(s)" },
  { id: "e3", kind: "contradicting", source_type: "feedback_theme", ref: {}, summary: "positive theme 'display' with 2 item(s) — satisfaction exists here" },
  { id: "e4", kind: "supporting", source_type: "trend_signal", ref: {}, summary: "trend 'ultrabook laptops' at 71.5/100 relative interest (not sales)" },
];

const state = { candidates: [CANDIDATE] };

vi.mock("../../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../../lib/api")>("../../lib/api");
  return {
    ...actual,
    opportunitiesApi: {
      list: vi.fn(() => Promise.resolve(state.candidates)),
      evidence: vi.fn(() => Promise.resolve(EVIDENCE)),
      refresh: vi.fn(() => Promise.resolve({ generated: 0, updated: 1, preserved: 0, skipped_rejected: 0, score_version: 1 })),
      setStatus: vi.fn((_id: string, status: string) => {
        state.candidates = [{ ...CANDIDATE, status }];
        return Promise.resolve(state.candidates[0]);
      }),
      settings: vi.fn(() =>
        Promise.resolve({
          weights: { local_gap: 0.25, feedback_unmet_need: 0.3, trend_momentum: 0.2, maturity_availability: 0.1, business_fit: 0.1, price_position: 0.05 },
          fit_categories: [{ slug: "laptops", fit: 0.8 }],
          location: "US",
          customer_segment: null,
          updated_at: "2026-11-25T12:00:00Z",
        }),
      ),
      updateSettings: vi.fn(() =>
        Promise.resolve({
          weights: {},
          fit_categories: [{ slug: "laptops", fit: 0.8 }],
          location: "US",
          customer_segment: null,
          updated_at: "2026-11-25T12:00:00Z",
        }),
      ),
      limitations: vi.fn(() =>
        Promise.resolve({
          limitations:
            "The score is a weighted opinion over limited evidence, not a forecast. No profitability is claimed anywhere: margin/cost data is absent in this release.",
        }),
      ),
    },
  };
});

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <OpportunitiesPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  state.candidates = [CANDIDATE];
  vi.clearAllMocks();
});

describe("OpportunitiesPage", () => {
  it("shows score and confidence as SEPARATE figures with the no-profit banner", async () => {
    renderPage();
    expect(await screen.findByText("Score 66.2")).toBeInTheDocument();
    expect(screen.getByText("0.79")).toBeInTheDocument();
    expect(screen.getByText("confidence separately:")).toBeInTheDocument();
    expect(screen.getAllByText(/No profitability is claimed/).length).toBeGreaterThanOrEqual(1);
  });

  it("expands the breakdown with weights and MISSING factors flagged", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByText("Laptops"));
    // the factor name appears in the breakdown AND the settings panel
    expect(screen.getAllByText("Local assortment gap").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("0.25")).toBeInTheDocument(); // the weight, displayed
    // the missing reason shows in the breakdown row AND the assumptions block
    expect(
      screen.getAllByText(/requires comparable prices AND margin\/cost data/).length,
    ).toBeGreaterThanOrEqual(2);
    expect(screen.getByText(/Check supplier availability and pricing/)).toBeInTheDocument();
  });

  it("separates supporting from contradicting evidence (§10.5)", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByText("Laptops"));
    expect(await screen.findByText("Supporting evidence")).toBeInTheDocument();
    expect(screen.getByText("Contradicting evidence")).toBeInTheDocument();
    expect(screen.getByText(/negative theme 'battery life' with 6 item\(s\)/)).toBeInTheDocument();
    expect(screen.getByText(/positive theme 'display' with 2 item\(s\)/)).toBeInTheDocument();
  });

  it("reviews a candidate and reports the honest refresh outcome", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByText("Laptops"));
    await user.selectOptions(screen.getByLabelText(/Review status for Laptops/), "under_review");
    await user.click(screen.getByRole("button", { name: "Refresh opportunities" }));
    expect(
      await screen.findByText(/Refreshed: 0 new, 1 updated, 0 review-protected, 0 rejected kept rejected\./),
    ).toBeInTheDocument();
  });

  it("edits weights in the settings panel (FR-061)", async () => {
    const user = userEvent.setup();
    renderPage();
    const weightInput = await screen.findByLabelText("Weight for Local assortment gap");
    await user.clear(weightInput);
    await user.type(weightInput, "0.4");
    await user.click(screen.getByRole("button", { name: "Save weights" }));
    expect(
      await screen.findByText(/Settings saved — run Refresh to re-score with the new weights\./),
    ).toBeInTheDocument();
  });
});

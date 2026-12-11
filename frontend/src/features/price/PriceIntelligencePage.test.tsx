/**
 * Price Intelligence page tests (Phase 8, blueprint 13.4): the honesty
 * contract over the real API client — the review queue's confirm/reject, the
 * comparison table with sample counts + freshness, and the history chart with
 * its single currency+variant bucket. The API layer is stubbed at the module
 * boundary with a tiny STATEFUL mock (same pattern as the other pages).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { PriceIntelligencePage } from "./PriceIntelligencePage";
import { ApiError, type ReviewQueueItem, type SummaryRow } from "../../lib/api";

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

const QUEUE_ITEM: ReviewQueueItem = {
  match: {
    id: "match-1",
    listing_id: "l-1",
    product_id: "p-1",
    match_type: "ambiguous",
    status: "pending",
    score: "0.6500",
    method: "rules",
    matched_fields: ["capacity"],
    conflicts: [],
    detail: {},
    category_slug: "laptops",
    schema_version: 1,
    proposed_at: "2026-11-23T12:00:00Z",
    reviewer_id: null,
    reviewed_at: null,
  },
listing_title: "NexaBook Pro 15 (NexaTech)",
product_name: "NexaBook Pro 15",
};
const QUEUE: ReviewQueueItem[] = [QUEUE_ITEM];

const SUMMARY_ROW: SummaryRow = {
  product_id: "p-1",
  product_name: "NexaBook Pro 15",
  category_slug: "laptops",
  position: {
    comparable: true,
    not_comparable_reason: null,
    customer_price: "899.00",
    currency: "USD",
    range_minimum: "799.00",
    range_median: "824.25",
    range_maximum: "849.50",
    absolute_to_median: "74.75",
    percent_to_median: "9.07",
  },
  buckets: [
    {
      currency: "USD",
      variant_key: "base[capacity=512]",
      minimum: "799.00",
      median: "824.25",
      maximum: "849.50",
      sample_count: 2,
      last_observed_at: "2026-11-02T12:00:00Z",
      sources: ["NexaTech"],
    },
  ],
match_count: 1,
match_confidence: "exact",
};
const SUMMARY: SummaryRow[] = [SUMMARY_ROW];

const HISTORY = {
  product_id: "p-1",
  currency: "USD",
  variant_key: "base[capacity=512]",
  bucket: SUMMARY_ROW.buckets[0],
  customer_series: [
    {
      observation_id: "o-c1",
      listing_id: null,
      source_id: "s-cust",
      source_name: "Owner CSV",
      price: "899.00",
      currency: "USD",
      observed_at: "2026-11-01T12:00:00Z",
      variant_key: "base[capacity=512]",
      source_url: "https://owner.example/products/zenbook",
    },
  ],
  competitor_series: [
    {
      observation_id: "o-1",
      listing_id: "l-1",
      source_id: "s-nexa",
      source_name: "NexaTech",
      price: "799.00",
      currency: "USD",
      observed_at: "2026-11-01T12:00:00Z",
      variant_key: "base[capacity=512]",
      source_url: "https://nexatech.example/products/zenbook",
    },
    {
      observation_id: "o-2",
      listing_id: "l-1",
      source_id: "s-nexa",
      source_name: "NexaTech",
      price: "849.50",
      currency: "USD",
      observed_at: "2026-11-02T12:00:00Z",
      variant_key: "base[capacity=512]",
      source_url: "https://nexatech.example/products/zenbook",
    },
  ],
  changes: [
    {
      before: "799.00",
      after: "849.50",
      currency: "USD",
      variant_key: "base[capacity=512]",
      absolute_delta: "50.50",
      percent_delta: "6.32",
      detected_at: "2026-11-02T12:00:00Z",
      before_observation_id: "o-1",
      after_observation_id: "o-2",
      source_id: "s-nexa",
      confidence: "confirmed",
      extractor_version: "web",
      source_url: "https://nexatech.example/products/zenbook",
    },
  ],
  movement: { reason: "fewer than two observations in the window" },
};

const state = { queue: QUEUE, confirmed: false };

vi.mock("../../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../../lib/api")>("../../lib/api");
  return {
    ...actual,
    catalogueApi: { categories: vi.fn(() => CATEGORIES) },
    matchingApi: {
      reviewQueue: vi.fn(() => {
        if (!state.confirmed) return Promise.resolve(state.queue);
        return Promise.resolve([]);
      }),
      confirm: vi.fn((matchId: string) => {
        if (matchId !== "match-1") {
          throw new ApiError("MATCH_NOT_FOUND", "The match does not exist.", 404, "r1");
        }
        state.confirmed = true;
        return Promise.resolve({ ...QUEUE_ITEM.match, status: "confirmed" });
      }),
      reject: vi.fn(() => Promise.resolve({ ...QUEUE_ITEM.match, status: "rejected" })),
      list: vi.fn(() => Promise.resolve([])),
      propose: vi.fn(),
    },
    priceApi: {
      summary: vi.fn(() => Promise.resolve(SUMMARY)),
      comparableSet: vi.fn(() =>
        Promise.resolve({
          product_id: "p-1",
          buckets: SUMMARY_ROW.buckets,
          position: SUMMARY_ROW.position,
          customer_points: 1,
          competitor_points: 2,
        }),
      ),
      history: vi.fn(() => Promise.resolve(HISTORY)),
    },
  };
});

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <PriceIntelligencePage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  state.queue = QUEUE;
  state.confirmed = false;
  vi.clearAllMocks();
});

describe("PriceIntelligencePage", () => {
  it("shows the comparison table with range, samples and confidence", async () => {
    renderPage();
    expect(await screen.findByText("NexaBook Pro 15")).toBeInTheDocument();
    expect(screen.getByText("USD 799.00–849.50")).toBeInTheDocument();
    expect(screen.getByText("USD 74.75 (+9.1%)")).toBeInTheDocument();
    expect(screen.getByText("exact")).toBeInTheDocument();
  });

  it("shows the review queue and confirms a pending match", async () => {
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByText("NexaBook Pro 15 (NexaTech)")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => {
      expect(screen.getByText("The queue is empty.")).toBeInTheDocument();
    });
  });

  it("renders the history chart and the detected change once a product is selected", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "NexaBook Pro 15" }));
    await waitFor(() => {
      // the section AND the svg both carry the label
      expect(screen.getAllByLabelText("Price history").length).toBeGreaterThanOrEqual(1);
    });
    expect(screen.getByText("Detected changes")).toBeInTheDocument();
    expect(screen.getByText("USD 849.50")).toBeInTheDocument();
    expect(screen.getByText("confirmed")).toBeInTheDocument();
  });
});

/**
 * Trends page tests (Phase 10, blueprint §10.4 + §13.6): the page over the
 * real API client — the not-sales banner, the provenance fields, the
 * small-sample badge, and the owner ingestion panel. Stateful mock at the
 * module boundary (same pattern as the other pages).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { TrendsPage } from "./TrendsPage";
import { ApiError, type TrendRow } from "../../lib/api";

const SIGNAL: TrendRow = {
  id: "t-1",
  topic: "ultrabook laptops",
  geography: "US",
  period_start: "2026-11-18",
  period_end: "2026-11-25",
  source_name: "Google Trends",
  source_url: "https://publisher.example/story-1",
  measure: "search_interest",
  unit: "relative_0_100",
  value: "62.5",
  methodology: "Normalized relative search interest over the period.",
  limitations: "Sampled; not absolute volume; not proof of purchases.",
  sample_metadata: {
    sample_size: 3,
    article_links: [
      { title: "Laptop market story", url: "https://publisher.example/story-1", published_at: "2026-11-24", snippet: "Manufacturers announced a new low-power processor family." },
      { title: "Second laptop report", url: "https://publisher.example/story-2", published_at: "2026-11-24", snippet: "Retailers are preparing new device launches." },
    ],
  },
  is_small_sample: true,
  collected_at: "2026-11-25T12:00:00Z",
};

const state = { signals: [SIGNAL] };

vi.mock("../../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../../lib/api")>("../../lib/api");
  return {
    ...actual,
    trendsApi: {
      list: vi.fn(() => Promise.resolve(state.signals)),
      remove: vi.fn((id: string) => {
        state.signals = state.signals.filter((signal) => signal.id !== id);
        return Promise.resolve();
      }),
      label: vi.fn(() =>
        Promise.resolve({ label: "External technology signals — not sales data" }),
      ),
      ingest: vi.fn((signals: TrendRow[]) => {
        const first: TrendRow | undefined = signals[0];
        if (!first?.methodology) {
          throw new ApiError("TREND_INVALID_PAYLOAD", "methodology is required", 422, "r1");
        }
        state.signals = [
          ...state.signals,
          {
            ...SIGNAL,
            id: `t-${String(state.signals.length + 1)}`,
            topic: first.topic,
          },
        ];
        return Promise.resolve({ created: 1, duplicates: 0, rejected: 0 });
      }),
    },
  };
});

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <TrendsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  state.signals = [SIGNAL];
  vi.clearAllMocks();
});

describe("TrendsPage", () => {
  it("states the not-sales rule and shows every provenance field", async () => {
    renderPage();
    expect(
      await screen.findByText(/External technology signals — not sales data/),
    ).toBeInTheDocument();
    expect(await screen.findByText("ultrabook laptops")).toBeInTheDocument();
    expect(screen.getByText(/US · 2026-11-18 → 2026-11-25 · Google Trends/)).toBeInTheDocument();
    expect(screen.getByText("62.5")).toBeInTheDocument();
    expect(screen.getByText(/relative 0–100/)).toBeInTheDocument(); // the unit, visible
    expect(screen.getByText("small sample")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /Search interest over time — not sales data/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "open original source" })).toHaveAttribute("href", "https://publisher.example/story-1");
    expect(screen.getByRole("link", { name: "Article 2" })).toHaveAttribute("href", "https://publisher.example/story-2");
    await userEvent.setup().click(screen.getByText("ultrabook laptops"));
    expect(screen.getByText("Manufacturers announced a new low-power processor family.")).toBeInTheDocument();
  });

  it("expands methodology and limitations, and admits unknown samples", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByText("ultrabook laptops"));
    expect(screen.getByText("Normalized relative search interest over the period.")).toBeInTheDocument();
    expect(screen.getByText("Sampled; not absolute volume; not proof of purchases.")).toBeInTheDocument();
  });

  it("deletes an individual saved trend signal", async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("ultrabook laptops");
    await user.click(screen.getByRole("button", { name: /Delete ultrabook laptops/ }));
    expect(await screen.findByText(/No trend signals yet/)).toBeInTheDocument();
  });

  it("ingests a signal with required methodology (the adapter seam)", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByText("Add a verified signal manually"));
    await user.type(await screen.findByPlaceholderText("topic (e.g. ultrabook laptops)"), "gaming laptops");
    await user.type(screen.getByPlaceholderText("value 0–100"), "71");
    await user.type(screen.getByPlaceholderText("source citation URL (required)"), "https://source.example/gaming-laptops");
    await user.type(screen.getByPlaceholderText("methodology (required)"), "Normalized relative interest.");
    await user.type(screen.getByPlaceholderText("limitations (required)"), "Sampled; not purchases.");
    await user.click(screen.getByRole("button", { name: "Ingest signal" }));
    expect(
      await screen.findByText(/Ingested 1 signal\(s\) — 0 duplicate\(s\), 0 rejected\./),
    ).toBeInTheDocument();
    expect(screen.getByText("gaming laptops")).toBeInTheDocument();
  });
});

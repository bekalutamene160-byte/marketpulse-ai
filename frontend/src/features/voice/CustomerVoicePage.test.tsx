/**
 * Customer Voice page tests (Phase 10, blueprint §10.3 + §13.6): the
 * inferred/observed SEPARATION (FR-053), the small-sample badges, the privacy
 * controls (text only where reuse is permitted), and the re-derive action.
 * Stateful mock at the module boundary.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { CustomerVoicePage } from "./CustomerVoicePage";
import { type FeedbackItemRow, type ThemeRow } from "../../lib/api";

const THEME: ThemeRow = {
  id: "th-1",
  theme: "battery life",
  stance: "negative",
  sample_size: 2,
  method: "keyword-lexicon",
  extractor_version: 1,
  evidence_item_ids: ["i-1", "i-2"],
  confidence: "0.2828",
  is_small_sample: true,
  limitations:
    "Themes are derived by deterministic keyword matching (lexicon v1), not human judgement. Reviews are public signals, not representative surveys; do not infer a whole market's preference from this sample.",
  product_id: null,
  category_slug: "laptops",
};

const ITEM_OK: FeedbackItemRow = {
  id: "i-1",
  external_ref: "r-1",
  source_name: "PublicReviews",
  source_url: "https://reviews.example/laptop-1",
  published_at: "2026-11-24",
  permission_basis: "Public reviews; terms permit aggregation.",
  reuse_permitted: true,
  text_included: true,
  text: "Battery drains fast but the screen is great.",
  product_id: null,
  category_slug: "laptops",
};

const ITEM_HIDDEN: FeedbackItemRow = {
  id: "i-2",
  external_ref: "r-2",
  source_name: "PrivateSource",
  source_url: null,
  published_at: "2026-11-24",
  permission_basis: "Aggregation permitted; excerpts not.",
  reuse_permitted: false,
  text_included: false,
  text: null,
  product_id: null,
  category_slug: "laptops",
};

const state = { themes: [THEME], items: [ITEM_OK, ITEM_HIDDEN] };

vi.mock("../../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../../lib/api")>("../../lib/api");
  return {
    ...actual,
    feedbackApi: {
      themes: vi.fn(() => Promise.resolve(state.themes)),
      items: vi.fn(() => Promise.resolve(state.items)),
      ingest: vi.fn(() => Promise.resolve({ created: 1, duplicates: 0, rejected: 0 })),
      remove: vi.fn((id: string) => {
        state.items = state.items.filter((item) => item.id !== id);
        return Promise.resolve();
      }),
      regenerateThemes: vi.fn(() => {
        state.themes = [{ ...THEME, sample_size: 3 }];
        return Promise.resolve({ themes: 1, items_considered: 2, extractor_version: 1 });
      }),
    },
  };
});

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <CustomerVoicePage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  state.themes = [THEME];
  state.items = [ITEM_OK, ITEM_HIDDEN];
  vi.clearAllMocks();
});

describe("CustomerVoicePage", () => {
  it("separates inferred themes from observed evidence (FR-053)", async () => {
    renderPage();
    expect(await screen.findByText("Themes (derived)")).toBeInTheDocument();
    expect(await screen.findByText("battery life")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByText(/Evidence library/));
    expect(screen.getByText("Evidence (observed)")).toBeInTheDocument();
    // the banner AND the theme's own limitations both carry the honesty rule
    expect(screen.getAllByText(/not representative surveys/).length).toBe(2);
    // v9.4.1 theme cards also render permitted supporting excerpts, so the
    // same quote legitimately appears in both the theme card and the evidence
    // library — assert presence, not uniqueness.
    expect((await screen.findAllByText("“Battery drains fast but the screen is great.”")).length).toBeGreaterThan(0);
    expect(screen.getByRole("link", { name: "open original feedback" })).toHaveAttribute("href", "https://reviews.example/laptop-1");
  });

  it("labels small samples and shows the stance", async () => {
    renderPage();
    expect(await screen.findByText("small sample")).toBeInTheDocument();
    expect(screen.getByText("negative")).toBeInTheDocument();
    expect(screen.getByText(/2 item\(s\) · method keyword-lexicon v1/)).toBeInTheDocument();
  });

  it("honors the privacy control on the wire", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByText(/Evidence library/));
    expect(
      await screen.findByText(/text not shown \(source does not permit reuse\)/),
    ).toBeInTheDocument();
    expect(screen.queryByText("“aggregation-only text”")).toBeNull();
  });

  it("re-derives themes deterministically", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Re-derive themes" }));
    expect(
      await screen.findByText(/Re-derived 1 theme\(s\) from 2 item\(s\)\./),
    ).toBeInTheDocument();
  });

  it("deletes an individual feedback evidence item", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByText(/Evidence library/));
    await screen.findByText("Evidence (observed)");
    await user.click(screen.getByRole("button", { name: "Delete feedback item from PublicReviews" }));
    expect(state.items.some((item) => item.id === "i-1")).toBe(false);
  });

  it("adds an item and clears the input", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByText("Add a reviewed feedback excerpt"));
    const input = await screen.findByPlaceholderText(
      /battery drains fast but the screen is great/,
    );
    await user.type(input, "the fan noise is terrible");
    await user.type(screen.getByPlaceholderText("https://original-source.example/review (required)"), "https://reviews.example/fan-noise");
    await user.click(screen.getByRole("button", { name: "Add item" }));
    await waitForInputClear(input);
  });
});

async function waitForInputClear(input: HTMLElement) {
  const { waitFor } = await import("@testing-library/react");
  await waitFor(() => { expect(input).toHaveValue(""); });
}

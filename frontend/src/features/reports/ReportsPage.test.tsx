/**
 * Reports page tests (Phase 13, FR-085): the drafts list, generation with the
 * title fallback, the stored snapshot view (limitations banner, section
 * tables, citations, export URLs), and delete. The API layer is stubbed at
 * the fetch boundary with a tiny STATEFUL mock (same pattern as the other
 * pages) so mutations are observable through refetches.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ReportsPage } from "./ReportsPage";

function reportRow(overrides: Record<string, unknown> = {}) {
  return {
    id: "r-1",
    kind: "market_snapshot",
    title: "November market snapshot",
    status: "final",
    params: {},
    sections: [
      {
        title: "Catalogue breadth",
        rows: [{ label: "Products tracked", value: 3 }],
        notes: null,
      },
    ],
    citations: [
      {
        entity_type: "product",
        entity_id: "11111111-1111-1111-1111-111111111111",
        label: "Zenbook 14",
        url: "https://retailer.example/products/zenbook-14",
        observed_at: "2026-11-25T10:00:00+00:00",
      },
    ],
    limitations: "Counts only stored records; no market totals.",
    report_version: 1,
    generated_at: "2026-11-25T12:00:00Z",
    generation_ms: 12,
    ...overrides,
  };
}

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
        <ReportsPage />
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

describe("ReportsPage", () => {
  it("lists drafts and generates a new one with the title fallback", async () => {
    const created = reportRow({ id: "r-2", title: "Market snapshot report" });
    const posts: Array<Record<string, unknown>> = [];
    let db = [reportRow()];
    fetchHandler = (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      const method = init?.method ?? "GET";
      if (url.endsWith("/api/v1/reports") && method === "POST") {
        const raw = init?.body;
        posts.push(typeof raw === "string" ? { body: JSON.parse(raw) as unknown } : {});
        db = [...db, created];
        return jsonResponse(created, 201);
      }
      if (url.endsWith("/api/v1/reports")) return jsonResponse(db);
      if (url.endsWith("/api/v1/reports/r-1")) return jsonResponse(reportRow());
      if (url.endsWith("/api/v1/reports/r-2")) return jsonResponse(created);
      return jsonResponse({}, 404);
    };
    renderPage();
    expect(await screen.findByText("November market snapshot")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Generate draft" }));
    await waitFor(() => {
      expect(posts.length).toBe(1);
    });
    // an empty title falls back to "<Kind label> report"
    expect(posts[0]?.body).toEqual({ kind: "market_snapshot", title: "Market snapshot report", params: {} });
    expect(await screen.findByText("Market snapshot report")).toBeTruthy();
  });

  it("opens a draft and shows the limitations banner, sections, citations, and export URLs", async () => {
    fetchHandler = (input) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/reports/r-1")) return jsonResponse(reportRow());
      if (url.endsWith("/api/v1/reports")) return jsonResponse([reportRow()]);
      return jsonResponse({}, 404);
    };
    renderPage();
    await userEvent.click(await screen.findByText("November market snapshot"));
    expect(await screen.findByText("Limitations.")).toBeTruthy();
    expect(screen.getByText(/Counts only stored records/)).toBeTruthy();
    expect(screen.getByText("Products tracked")).toBeTruthy();
    expect(screen.getByText("3")).toBeTruthy();
    expect(screen.getByText(/Zenbook 14/)).toBeTruthy();
    const mdLink = screen.getByText("Export .md").closest("a");
    expect(mdLink?.getAttribute("href")).toBe("/api/v1/reports/r-1/export?format=markdown");
    const csvLink = screen.getByText("Export .csv").closest("a");
    expect(csvLink?.getAttribute("href")).toBe("/api/v1/reports/r-1/export?format=csv");
  });

  it("deletes a draft and refetches the list", async () => {
    let db = [reportRow()];
    fetchHandler = (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      const method = init?.method ?? "GET";
      if (url.endsWith("/api/v1/reports/r-1") && method === "DELETE") {
        db = [];
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/api/v1/reports")) return jsonResponse(db);
      if (url.endsWith("/api/v1/reports/r-1")) return jsonResponse(reportRow());
      return jsonResponse({}, 404);
    };
    renderPage();
    await userEvent.click(await screen.findByText("November market snapshot"));
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("No reports yet — generate one above.")).toBeTruthy();
  });
});

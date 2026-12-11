/**
 * AISummaryCard tests (v9.7): the payload normalization contract.
 *
 * The v9.6 card shipped the page's raw loaded data to an API that only
 * accepted objects - every page that loads a row ARRAY (catalogue,
 * competitors, trends, …) got a 422 and the card showed "unavailable". The
 * card must send a normalized OBJECT: arrays wrapped under "items", null
 * while loading becomes {} (no request until data exists), primitives
 * wrapped as {value}.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { AISummaryCard } from "./AISummaryCard";

function renderCard(payload: unknown) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AISummaryCard page="competitors" title="Competitors" payload={payload} />
    </QueryClientProvider>,
  );
}

// fetch-mock helpers: never String() a possibly-non-string fetch argument
// (URL/Request/Blob) — eslint's no-base-to-string guards against
// "[object Object]" silent failures; extract only real strings.
function toUrlString(input: unknown): string {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.toString();
  if (input instanceof Request) return input.url;
  return "";
}

function toBodyString(body: unknown): string {
  return typeof body === "string" ? body : "";
}

function lastSummaryBody(): Record<string, unknown> {
  const calls = vi.mocked(fetch).mock.calls;
  for (let i = calls.length - 1; i >= 0; i -= 1) {
    const init = calls[i]?.[1];
    if (init?.method === "POST" && toUrlString(calls[i]?.[0]).includes("/insights/summary")) {
      return JSON.parse(toBodyString(init.body)) as Record<string, unknown>;
    }
  }
  throw new Error("no summary POST was made");
}

describe("AISummaryCard payload normalization", () => {
  it("wraps a row array under items (the 422 regression)", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ mode: "deterministic", model: "d" }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            page: "competitors",
            summary: "Two competitors tracked.",
            highlights: [],
            evidence_notes: [],
            mode: "deterministic",
            model: "deterministic-template",
          }),
          { status: 200 },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    renderCard([{ name: "Amazon" }, { name: "Apple" }]);
    await waitFor(() => {
      expect(screen.getByText("Two competitors tracked.")).toBeTruthy();
    });
    expect(lastSummaryBody().payload).toEqual({
      items: [{ name: "Amazon" }, { name: "Apple" }],
    });
  });

  it("keeps an object payload as the object", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ mode: "deterministic", model: "d" }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            page: "monitoring",
            summary: "All healthy.",
            highlights: [],
            evidence_notes: [],
            mode: "deterministic",
            model: "deterministic-template",
          }),
          { status: 200 },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    renderCard({ sources: 3, failing: 0 });
    await waitFor(() => {
      expect(screen.getByText("All healthy.")).toBeTruthy();
    });
    expect(lastSummaryBody().payload).toEqual({ sources: 3, failing: 0 });
  });

  it("never requests a summary while the payload is null (loading)", () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ mode: "deterministic", model: "d" }), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    renderCard(null);
    // the decorative capabilities pill may load, but NO summary POST happens
    const posted = fetchMock.mock.calls.filter((call) => {
      const init = call[1] as RequestInit | undefined;
      return init?.method === "POST" && toUrlString(call[0]).includes("/insights/summary");
    });
    expect(posted).toHaveLength(0);
  });
});

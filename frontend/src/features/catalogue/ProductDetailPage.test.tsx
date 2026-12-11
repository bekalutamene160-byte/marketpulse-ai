/**
 * Product detail tests: category-aware attributes with schema labels, and the
 * append-only history contract (record an observation -> history grows, newest
 * first; the current projection moves). Fetch is stubbed at the boundary.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { vi } from "vitest";

import { ProductDetailPage } from "./ProductDetailPage";

const CATEGORY = {
  id: "cat-1",
  slug: "laptops",
  display_name: "Laptops",
  schema_version: 2,
  attributes_schema: {
    required: ["ram_gb"],
    properties: {
      ram_gb: { type: "integer", label: "RAM" },
      storage_gb: { type: "integer", label: "Storage" },
    },
  },
  comparison_profile: {},
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

const PRODUCT = {
  id: "p-1",
  category_id: "cat-1",
  display_name: "NexaBook Pro 15",
  brand: "NexaTech",
  manufacturer: null,
  canonical_model: "NexaBook Pro 15",
  sku: null,
  gtin: null,
  canonical_url: null,
  attributes: { ram_gb: 16, storage_gb: 512 },
  attributes_schema_version: 2,
  identity_key: "laptops:nexatech:nexabook-pro-15",
  lifecycle_status: "active",
  current_price: "1199.00",
  current_currency: "USD",
  current_availability: "in_stock",
  last_observed_at: "2026-11-21T12:00:00Z",
  created_at: "2026-11-21T09:00:00Z",
  updated_at: "2026-11-21T12:00:00Z",
};

const HISTORY = {
  items: [
    {
      id: "o-2",
      product_id: "p-1",
      listing_id: null,
      source_id: "s-1",
      capture_method: "manual",
      observed_at: "2026-11-21T12:00:00Z",
      collected_at: "2026-11-21T12:00:05Z",
      price: "1199.00",
      currency: "USD",
      availability: "in_stock",
      attributes_snapshot: {},
      source_url: null,
      quality_status: "accepted",
    },
    {
      id: "o-1",
      product_id: "p-1",
      listing_id: null,
      source_id: "s-1",
      capture_method: "csv",
      observed_at: "2026-11-20T08:00:00Z",
      collected_at: "2026-11-20T08:00:05Z",
      price: "1299.99",
      currency: "USD",
      availability: "in_stock",
      attributes_snapshot: {},
      source_url: null,
      quality_status: "accepted",
    },
  ],
  next_cursor: null,
  limit: 50,
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function stubFetch(handler: (url: string, method: string) => Response): ReturnType<typeof vi.fn> {
  const mock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    return Promise.resolve(handler(url, init?.method ?? "GET"));
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

function renderDetail(): void {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/catalogue/p-1"]}>
        <Routes>
          <Route path="/catalogue/:productId" element={<ProductDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("renders category-aware attributes with schema labels and the history table", async () => {
  stubFetch((url) => {
    if (url.includes("/history")) return jsonResponse(HISTORY);
    if (url.includes("/sources")) return jsonResponse([]);
    if (url.includes("/categories")) return jsonResponse([CATEGORY]);
    return jsonResponse(PRODUCT);
  });
  renderDetail();

  expect(await screen.findByRole("heading", { name: "NexaBook Pro 15" })).toBeInTheDocument();
  // Attribute values are labelled through the CATEGORY schema, not raw keys.
  expect(screen.getByText("RAM")).toBeInTheDocument();
  expect(screen.getByText("512")).toBeInTheDocument();
  // History is newest first with the previous price preserved (append-only).
  const priceCells = screen.getAllByRole("cell", { name: /1299\.99|1199\.00/ });
  expect(priceCells[0]).toHaveTextContent("1199.00");
  expect(priceCells[1]).toHaveTextContent("1299.99");
});

it("records an observation and cites a manual source", async () => {
  // The sources list is DYNAMIC: the inline "Add source" flow must appear in the
  // refetched list, exactly like the real server would return it.
  const createdSources: Record<string, unknown>[] = [];
  const fetchMock = stubFetch((url, method) => {
    // Order matters: the history URL carries a query string, so match by
    // substring (endsWith would miss "?limit=50").
    if (url.includes("/history")) return jsonResponse(HISTORY);
    if (url.includes("/observations") && method === "POST") return jsonResponse(HISTORY.items[0], 201);
    if (url.includes("/sources") && method === "POST") {
      const source = {
        id: "s-new", organization_id: "org", name: "Manual entry", source_type: "manual",
        is_customer_owned: true, created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      };
      createdSources.push(source);
      return jsonResponse(source, 201);
    }
    if (url.includes("/sources")) return jsonResponse(createdSources);
    if (url.includes("/categories")) return jsonResponse([CATEGORY]);
    return jsonResponse(PRODUCT);
  });
  renderDetail();

  await screen.findByRole("heading", { name: "NexaBook Pro 15" });
  // No sources yet: the inline manual-source flow appears first (honest provenance).
  await userEvent.type(screen.getByLabelText("Source name"), "Manual entry");
  await userEvent.click(screen.getByRole("button", { name: "Add source" }));

  await userEvent.selectOptions(await screen.findByLabelText("Source *"), "s-new");
  await userEvent.type(screen.getByLabelText("Price"), "1099.50");
  await userEvent.type(screen.getByLabelText("Currency (ISO 4217)"), "usd");
  await userEvent.selectOptions(screen.getByLabelText("Availability"), "in_stock");
  await userEvent.click(screen.getByRole("button", { name: "Record observation" }));

  const observationCall = fetchMock.mock.calls.find(
    ([url, init]) =>
      String(url).endsWith("/observations") && (init as RequestInit | undefined)?.method === "POST",
  );
  expect(observationCall).toBeDefined();
  const observationInit = observationCall?.[1] as RequestInit | undefined;
  const body = JSON.parse(observationInit?.body as string) as Record<string, unknown>;
  expect(body).toMatchObject({
    source_id: "s-new",
    capture_method: "manual",
    price: "1099.50",
    currency: "USD",
    availability: "in_stock",
  });
});

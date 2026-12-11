/**
 * Catalogue page tests: the explicit states (loading/empty/error/success) and the
 * ADR-006 UI contract — attribute fields are GENERATED from the category schema,
 * so a new category changes the form without a code change. The API layer is
 * stubbed at the fetch boundary (same pattern as the auth tests).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { vi } from "vitest";

import { CataloguePage } from "./CataloguePage";

const CATEGORY = {
  id: "cat-1",
  slug: "laptops",
  display_name: "Laptops",
  schema_version: 1,
  attributes_schema: {
    required: ["ram_gb"],
    properties: {
      ram_gb: { type: "integer", label: "RAM", minimum: 1 },
      screen_inches: { type: "number", label: "Screen" },
      processor_family: { type: "string", label: "Processor", enum: ["intel", "amd"] },
      touchscreen: { type: "boolean", label: "Touchscreen" },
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
  canonical_model: null,
  sku: null,
  gtin: null,
  canonical_url: null,
  attributes: { ram_gb: 16, screen_inches: 15.6 },
  attributes_schema_version: 1,
  identity_key: "laptops:nexatech:nexabook-pro-15",
  lifecycle_status: "active",
  current_price: "1299.99",
  current_currency: "USD",
  current_availability: "in_stock",
  last_observed_at: "2026-11-21T10:00:00Z",
  created_at: "2026-11-21T09:00:00Z",
  updated_at: "2026-11-21T10:00:00Z",
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function renderCatalogue(): void {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/catalogue"]}>
        <Routes>
          <Route path="/catalogue" element={<CataloguePage />} />
          <Route path="/catalogue/:productId" element={<p>detail-page</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function stubFetch(handler: (url: string, method: string) => Response): ReturnType<typeof vi.fn> {
  const mock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    return Promise.resolve(handler(url, init?.method ?? "GET"));
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

it("shows the products table with projection data (success state)", async () => {
  stubFetch((url) => {
    if (url.includes("/categories")) return jsonResponse([CATEGORY]);
    return jsonResponse({ items: [PRODUCT], total: 1, limit: 50, offset: 0 });
  });
  renderCatalogue();

  expect(await screen.findByRole("cell", { name: /NexaBook Pro 15/ })).toBeInTheDocument();
  // v9.7.3: one canonical money layout across the whole app (Intl-formatted,
  // currency code first).
  expect(screen.getByText("USD 1,299.99")).toBeInTheDocument();
  expect(screen.getByText("in_stock")).toBeInTheDocument();
  expect(screen.getByText("1 product")).toBeInTheDocument();
});

it("shows the empty state when the catalogue is empty", async () => {
  stubFetch((url) => {
    if (url.includes("/categories")) return jsonResponse([CATEGORY]);
    return jsonResponse({ items: [], total: 0, limit: 50, offset: 0 });
  });
  renderCatalogue();

  expect(await screen.findByText("No products yet")).toBeInTheDocument();
});

it("shows an honest error state with retry", async () => {
  stubFetch((url) => {
    if (url.includes("/categories")) return jsonResponse([CATEGORY]);
    return jsonResponse(
      { error: { code: "INTERNAL_ERROR", message: "Unexpected failure.", request_id: "r1" } },
      500,
    );
  });
  renderCatalogue();

  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
});

it("generates attribute fields from the category schema and creates the product", async () => {
  const fetchMock = stubFetch((url, method) => {
    if (url.includes("/categories")) return jsonResponse([CATEGORY]);
    if (url.endsWith("/products") && method === "POST") {
      // Echo the created product: the response the form invalidates on.
      return jsonResponse({ ...PRODUCT, id: "p-new" }, 201);
    }
    return jsonResponse({ items: [PRODUCT], total: 1, limit: 50, offset: 0 });
  });
  renderCatalogue();

  await userEvent.click(await screen.findByRole("button", { name: "New product" }));
  await userEvent.selectOptions(screen.getByLabelText("Category *"), "cat-1");
  await userEvent.type(screen.getByLabelText("Product name *"), "NexaBook Pro 15");
  await userEvent.type(screen.getByLabelText("Brand *"), "NexaTech");

  // Schema-driven fields exist BEFORE any hardcoding: integer, enum and boolean.
  const ramField = screen.getByLabelText("RAM *");
  await userEvent.clear(ramField);
  await userEvent.type(ramField, "16");
  await userEvent.selectOptions(screen.getByLabelText("Processor"), "intel");
  await userEvent.click(screen.getByLabelText("Touchscreen"));
  const screenField = screen.getByLabelText("Screen");
  await userEvent.type(screenField, "15.6");

  await userEvent.click(screen.getByRole("button", { name: "Create product" }));

  const createCall = fetchMock.mock.calls.find(
    ([url, init]) =>
      String(url).endsWith("/products") && (init as RequestInit | undefined)?.method === "POST",
  );
  expect(createCall).toBeDefined();
  const createInit = createCall?.[1] as RequestInit | undefined;
  const body = JSON.parse(createInit?.body as string) as {
    attributes: Record<string, unknown>;
  };
  expect(body.attributes).toEqual({
    ram_gb: 16,
    screen_inches: 15.6,
    processor_family: "intel",
    touchscreen: true,
  });
});

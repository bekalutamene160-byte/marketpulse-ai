/**
 * Sources page tests (Phase 6): the honest lifecycle over the real API client —
 * register (pending), inspect (capability report with statuses), approve with a
 * category binding, sync (202 + Idempotency-Key), pause/resume, and health that
 * shows failures instead of hiding them. The API layer is stubbed at the fetch
 * boundary (same pattern as the other pages) with a tiny STATEFUL mock so
 * mutations are observable through refetches.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SourcesPage } from "./SourcesPage";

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

function makeSource(overrides: Record<string, unknown> = {}) {
  return {
    id: "src-web-1",
    organization_id: "org-1",
    name: "Example Electronics",
    source_type: "web",
    is_customer_owned: true,
    status: "pending",
    source_url: "https://example.com/catalogue",
    capability_report: null,
    last_inspected_at: null,
    last_sync_at: null,
    last_sync_ok_at: null,
    last_sync_error_code: null,
    last_sync_error_message: null,
    sync_failure_streak: 0,
    sync_cadence_seconds: null,
    next_sync_at: null,
    sync_category_slug: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

const REPORT = {
  extractor_version: "web-jsonld-v1",
  start_url: "https://example.com/catalogue",
  final_url: "https://example.com/catalogue",
  title: "Example catalogue",
  pages_fetched: 1,
  robots: { fetched: true, unreachable: false, rules: 1 },
  capabilities: {
    list_products: ["verified", "3 product record(s) extracted from 1 page(s)."],
    read_prices: ["verified", "3 of 3 record(s) carry a parseable price."],
    read_availability: ["unknown", "0 of 3 record(s) state availability."],
    pagination: ["unknown", "Pagination was not probed in this bounded inspection."],
  },
  samples: [
    {
      title: "NexaBook 14",
      price: "649.00",
      price_text: "$649.00",
      currency: "USD",
      availability: null,
      url: "https://example.com/p/1",
      source: "jsonld",
    },
  ],
};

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
        <SourcesPage />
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

describe("SourcesPage", () => {
  it("lists web sources and opens the lifecycle detail", async () => {
    const source = makeSource();
    fetchHandler = (input) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/sources")) return jsonResponse([source]);
      if (url.endsWith("/api/v1/categories")) return jsonResponse(CATEGORIES);
      if (url.endsWith("/api/v1/sources/src-web-1")) return jsonResponse(source);
      return jsonResponse({}, 404);
    };
    renderPage();
    expect(await screen.findByText("Example Electronics")).toBeTruthy();
    await userEvent.click(screen.getByText("Example Electronics"));
    expect(await screen.findByText("https://example.com/catalogue")).toBeTruthy();
    expect(await screen.findByText("pending")).toBeTruthy();
  });

  it("registers a website and shows it after refetch", async () => {
    const registered = makeSource({
      id: "src-web-2",
      name: "New Shop",
      source_url: "https://new.example.com",
    });
    const db = [makeSource()];
    fetchHandler = (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/sources/web") && init?.method === "POST") {
        db.push(registered);
        return jsonResponse(registered, 201);
      }
      if (url.endsWith("/api/v1/sources")) return jsonResponse(db);
      if (url.endsWith("/api/v1/categories")) return jsonResponse(CATEGORIES);
      if (url.endsWith("/api/v1/sources/src-web-2")) return jsonResponse(registered);
      if (url.endsWith("/api/v1/sources/src-web-1")) return jsonResponse(db[0]);
      return jsonResponse({}, 404);
    };
    renderPage();
    await userEvent.type(await screen.findByLabelText("Name"), "New Shop");
    await userEvent.type(screen.getByLabelText("Catalogue URL (https)"), "https://new.example.com");
    await userEvent.click(screen.getByRole("button", { name: "Register" }));
    expect(await screen.findByText("New Shop")).toBeTruthy();
  });

  it("shows the honest capability report after inspection", async () => {
    const inspected = makeSource({ status: "inspected" });
    fetchHandler = (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/inspect") && init?.method === "POST") return jsonResponse(REPORT);
      if (url.endsWith("/api/v1/sources")) return jsonResponse([makeSource()]);
      if (url.endsWith("/api/v1/categories")) return jsonResponse(CATEGORIES);
      if (url.endsWith("/api/v1/sources/src-web-1")) return jsonResponse(inspected);
      return jsonResponse({}, 404);
    };
    renderPage();
    await userEvent.click(await screen.findByText("Example Electronics"));
    await userEvent.click(await screen.findByRole("button", { name: "Inspect" }));
    expect(
      await screen.findByText("Capability report (extractor web-jsonld-v1, 1 page(s))"),
    ).toBeTruthy();
    // Two capabilities are verified (list + prices); the others stay unknown.
    expect(screen.getAllByText("verified")).toHaveLength(2);
    expect(screen.getAllByText("unknown")).toHaveLength(2);
    expect(screen.getByText("NexaBook 14 — $649.00 USD")).toBeTruthy();
  });

  it("sends the Idempotency-Key on sync and shows an approved source's health", async () => {
    const syncHeaders: Array<Record<string, string>> = [];
    const approved = makeSource({
      status: "approved",
      capability_report: { capabilities: { list_products: ["verified", "3 products"] } },
      sync_category_slug: "laptops",
      sync_cadence_seconds: 86400,
      next_sync_at: "2026-01-02T00:00:00Z",
      last_sync_ok_at: "2026-01-01T12:00:00Z",
      last_sync_at: "2026-01-01T12:00:00Z",
    });
    fetchHandler = (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      const headers = (init?.headers ?? {}) as Record<string, string>;
      if (url.endsWith("/sync") && init?.method === "POST") {
        syncHeaders.push(headers);
        return jsonResponse({ workflow_run_id: "run-9", status: "queued", duplicate: false }, 202);
      }
      if (url.endsWith("/api/v1/sources")) return jsonResponse([approved]);
      if (url.endsWith("/api/v1/categories")) return jsonResponse(CATEGORIES);
      if (url.endsWith("/api/v1/sources/src-web-1")) return jsonResponse(approved);
      return jsonResponse({}, 404);
    };
    renderPage();
    await userEvent.click(await screen.findByText("Example Electronics"));
    await userEvent.click(await screen.findByRole("button", { name: "Sync now" }));
    await userEvent.click(await screen.findByRole("button", { name: "Sync now" }));
    expect(syncHeaders.length).toBe(2);
    for (const headers of syncHeaders) {
      expect(headers["Idempotency-Key"]).toBeTruthy();
    }
    expect(await screen.findByText("collected")).toBeTruthy();
  });

  it("surfaces failed collection health instead of pretending it is current", async () => {
    const failing = makeSource({
      status: "approved",
      sync_category_slug: "laptops",
      last_sync_at: "2026-01-02T00:00:00Z",
      last_sync_error_code: "SOURCE_ACCESS_DENIED",
      sync_failure_streak: 2,
    });
    fetchHandler = (input) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/api/v1/sources")) return jsonResponse([failing]);
      if (url.endsWith("/api/v1/categories")) return jsonResponse(CATEGORIES);
      if (url.endsWith("/api/v1/sources/src-web-1")) return jsonResponse(failing);
      return jsonResponse({}, 404);
    };
    renderPage();
    await userEvent.click(await screen.findByText("Example Electronics"));
    expect(await screen.findByText("failed (SOURCE_ACCESS_DENIED)")).toBeTruthy();
  });

  it("updates the collection cadence for an approved source (Phase 13, §9.4)", async () => {
    const approved = makeSource({
      status: "approved",
      sync_category_slug: "laptops",
      sync_cadence_seconds: 86400,
      next_sync_at: "2026-01-02T00:00:00Z",
      last_sync_ok_at: "2026-01-01T12:00:00Z",
    });
    const scheduled = { ...approved, sync_cadence_seconds: 604800 };
    const puts: Array<Record<string, unknown>> = [];
    fetchHandler = (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      if (url.endsWith("/schedule") && init?.method === "PUT") {
        const raw = init.body;
        puts.push(typeof raw === "string" ? { body: JSON.parse(raw) as unknown } : {});
        return jsonResponse(scheduled);
      }
      if (url.endsWith("/api/v1/sources")) return jsonResponse([approved]);
      if (url.endsWith("/api/v1/categories")) return jsonResponse(CATEGORIES);
      if (url.endsWith("/api/v1/sources/src-web-1")) return jsonResponse(approved);
      return jsonResponse({}, 404);
    };
    renderPage();
    await userEvent.click(await screen.findByText("Example Electronics"));
    expect(await screen.findByText(/current: 24h/)).toBeTruthy();
    await userEvent.selectOptions(
      await screen.findByRole("combobox", { name: "Update collection cadence" }),
      "168",
    );
    await userEvent.click(screen.getByRole("button", { name: "Save schedule" }));
    await waitFor(() => {
      expect(puts.length).toBe(1);
    });
    expect(puts[0]?.body).toEqual({ cadence_seconds: 604800 });
  });

  it("connects an API store, shows the one-time webhook secret once, and approves (Phase 14)", async () => {
    const connected = makeSource({
      id: "src-api-1",
      name: "NexaTech demo store",
      source_type: "api",
      source_url: "http://localhost:8901",
      status: "pending",
      capability_report: null,
    });
    const approved = { ...connected, status: "approved", sync_category_slug: "laptops" };
    let listed: Array<Record<string, unknown>> = [];
    let currentSource: Record<string, unknown> = connected;
    const inspection = {
      connector: "woocommerce",
      reachable: true,
      probe_status: "ok",
      capabilities: {
        catalogue: ["verified", "3 product(s) returned by the bounded probe (page 1, 5 records)."],
        read_prices: ["verified", "3 of 3 probed record(s) carry a parseable price."],
      },
      is_demo_data: true,
      note: "Demo store: this connection serves clearly-labelled synthetic data.",
    };
    fetchHandler = (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      const method = init?.method ?? "GET";
      if (url.endsWith("/api/v1/sources") && method === "GET") return jsonResponse(listed);
      if (url.endsWith("/api/v1/categories")) return jsonResponse(CATEGORIES);
      if (url.endsWith("/api/v1/sources/api") && method === "POST") {
        return jsonResponse(
          {
            source: connected,
            webhook_url: "/api/v1/webhooks/woocommerce/src-api-1",
            webhook_secret: "whsec_one_time_9f2c",
            consumer_key_hint: "ck_nex…emo",
          },
          201,
        );
      }
      if (url.includes("/sources/api/") && url.endsWith("/inspect")) return jsonResponse(inspection);
      if (url.includes("/sources/api/") && url.endsWith("/approve")) {
        currentSource = approved;
        listed = [approved];
        return jsonResponse(approved);
      }
      if (url.includes("/sources/api/") && url.endsWith("/webhook-events")) return jsonResponse([]);
      if (url.includes("/sources/api/")) {
        return jsonResponse({
          source: currentSource,
          webhook_url: "/api/v1/webhooks/woocommerce/src-api-1",
          consumer_key_hint: "ck_nex…emo",
          credentials_stored: true,
          is_demo_data: true,
        });
      }
      if (url.endsWith("/api/v1/sources/src-api-1")) return jsonResponse(currentSource);
      return jsonResponse({}, 404);
    };
    renderPage();
    await userEvent.type(await screen.findByLabelText("Store name"), "NexaTech demo store");
    await userEvent.type(screen.getByLabelText("Store base URL"), "http://localhost:8901");
    await userEvent.type(screen.getByLabelText("Consumer key"), "ck_nexatech_demo");
    await userEvent.type(screen.getByLabelText("Consumer secret"), "cs_nexatech_demo");
    await userEvent.click(screen.getByRole("button", { name: "Connect" }));
    // the ONE-TIME secret (FR-014) and the delivery URL are shown after connect
    expect(await screen.findByText("whsec_one_time_9f2c")).toBeInTheDocument();
    expect(screen.getByText("/api/v1/webhooks/woocommerce/src-api-1")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Inspect store" }));
    expect(await screen.findByText("demo data labelled")).toBeInTheDocument();
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Category for API collection" }),
      "laptops",
    );
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    // approved: the setup card closes and the API-store list shows the webhook card
    expect(await screen.findByText("API stores")).toBeInTheDocument();
    expect(screen.queryByText("whsec_one_time_9f2c")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "NexaTech demo store" }));
    expect(await screen.findByText(/LABELLED \(synthetic\)/)).toBeInTheDocument();
    expect(screen.getByText(/credentials stored: yes/)).toBeInTheDocument();
  });
});

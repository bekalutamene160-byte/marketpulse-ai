/**
 * Import page tests (Phase 4, FR-013): the explicit four-step flow works over the
 * real API client — upload (raw bytes), mapping prefilled from headers, preview
 * showing rejected rows with reasons, explicit commit, idempotent duplicate result.
 * The API layer is stubbed at the fetch boundary (same pattern as the other pages).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";

import { ImportPage } from "./ImportPage";

const CATEGORY = {
  id: "cat-1",
  slug: "laptops",
  display_name: "Laptops",
  schema_version: 1,
  attributes_schema: {
    required: ["ram_gb"],
    properties: {
      ram_gb: { type: "integer", label: "RAM", minimum: 1 },
      storage_gb: { type: "integer", label: "Storage" },
    },
  },
  comparison_profile: {},
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

const SOURCE = {
  id: "src-1",
  organization_id: "org-1",
  name: "Feed CSV",
  source_type: "csv",
  is_customer_owned: true,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

const UPLOAD_REPORT = {
  evidence_id: "ev-1",
  source_id: "src-1",
  filename: "feed.csv",
  size_bytes: 120,
  checksum_sha256: "abc123def4567890abc123def4567890abc123def4567890abc123def4567890",
  columns: ["Product Name", "Brand", "SKU", "Price", "Currency", "Availability", "RAM"],
  delimiter: ",",
  row_count: 2,
  sample_rows: [{ "Product Name": "NexaBook Pro 15", Brand: "Nexa", SKU: "NB-1", Price: "1299.99" }],
};

const PREVIEW_REPORT = {
  evidence_id: "ev-1",
  category_slug: "laptops",
  columns: UPLOAD_REPORT.columns,
  total_rows: 2,
  accepted: 1,
  rejected: [{ row_index: 1, reason: "availability must be one of: in_stock, out_of_stock" }],
  samples: [
    {
      row_index: 0,
      display_name: "NexaBook Pro 15",
      brand: "Nexa",
      external_id: "NB-1",
      price: "1299.99",
      currency: "USD",
      availability: "in_stock",
    },
  ],
};

const COMMIT_RESULT = {
  status: "committed",
  run_id: "run-1",
  accepted: 1,
  rejected: [],
  product_ids: ["p-1"],
  message: "Imported 1 row(s); 0 rejected.",
};

const RUN = {
  id: "run-1",
  organization_id: "org-1",
  source_id: "src-1",
  run_type: "csv_import",
  status: "completed",
  attempt: 1,
  records_seen: 2,
  records_accepted: 1,
  records_rejected: 1,
  error_classification: "row_validation",
  evidence_id: "ev-1",
  mapping_fingerprint: "f".repeat(64),
  started_at: "2026-11-22T12:00:00Z",
  finished_at: "2026-11-22T12:00:05Z",
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function renderImport(): void {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/imports"]}>
        <ImportPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

type Handler = (url: string, method: string, init?: RequestInit) => Response;

function stubFetch(handler: Handler): ReturnType<typeof vi.fn> {
  const mock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    return Promise.resolve(handler(url, init?.method ?? "GET", init));
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

async function pickSourceCategoryAndUpload(): Promise<void> {
  const user = userEvent.setup();
  // Wait for the async option lists before selecting (react-query resolves fetches).
  await screen.findByRole("option", { name: /Feed CSV/ });
  await screen.findByRole("option", { name: "Laptops" });
  await user.selectOptions(screen.getByLabelText(/Source/), "src-1");
  await user.selectOptions(screen.getByLabelText(/Category/), "laptops");
  const csv = "Product Name,Brand,SKU,Price,Currency,Availability,RAM\nA,N,1,1.00,USD,in_stock,8\n";
  await user.upload(
    screen.getByLabelText(/CSV file/),
    new File([csv], "feed.csv", { type: "text/csv" }),
  );
  await user.click(screen.getByRole("button", { name: /Upload & inspect/ }));
}

it("walks upload → mapping → preview → commit end to end", async () => {
  stubFetch((url, method) => {
    if (method === "POST" && url.includes("/import/upload")) return jsonResponse(UPLOAD_REPORT, 201);
    if (method === "POST" && url.includes("/import/preview")) return jsonResponse(PREVIEW_REPORT);
    if (method === "POST" && url.includes("/import/commit")) return jsonResponse(COMMIT_RESULT);
    if (url.includes("/imports") && method === "GET") return jsonResponse([RUN]);
    if (url.includes("/categories")) return jsonResponse([CATEGORY]);
    return jsonResponse([SOURCE]);
  });
  renderImport();

  await pickSourceCategoryAndUpload();

  // The upload report is shown with shape + checksum, and the mapping is prefilled
  // from the loose header match ("Product Name" -> display_name).
  expect(await screen.findByText(/feed\.csv/)).toBeInTheDocument();
  expect(screen.getByText(/2 data rows/)).toBeInTheDocument();
  expect(screen.getByLabelText("Product name (required)")).toHaveValue("Product Name");
  expect(screen.getByLabelText("RAM")).toHaveValue("RAM");

  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: /Preview/ }));

  expect(await screen.findByText(/1 of 2 rows would be accepted/)).toBeInTheDocument();
  expect(screen.getByText(/availability must be one of/)).toBeInTheDocument();
  expect(screen.getByText("NexaBook Pro 15")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: /Commit import/ }));
  expect(await screen.findByText("Import committed")).toBeInTheDocument();
  expect(screen.getByText("Imported 1 row(s); 0 rejected.")).toBeInTheDocument();
});

it("shows the idempotent duplicate result when the same file is re-committed", async () => {
  stubFetch((url, method) => {
    if (method === "POST" && url.includes("/import/upload")) return jsonResponse(UPLOAD_REPORT, 201);
    if (method === "POST" && url.includes("/import/preview")) return jsonResponse({ ...PREVIEW_REPORT, rejected: [], accepted: 2 });
    if (method === "POST" && url.includes("/import/commit")) {
      return jsonResponse({
        status: "duplicate",
        run_id: "run-1",
        accepted: 2,
        rejected: [],
        product_ids: [],
        message: "This exact file and mapping were already imported; no new observations were created.",
      });
    }
    if (url.includes("/imports") && method === "GET") return jsonResponse([RUN]);
    if (url.includes("/categories")) return jsonResponse([CATEGORY]);
    return jsonResponse([SOURCE]);
  });
  renderImport();

  await pickSourceCategoryAndUpload();
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: /Preview/ }));
  await user.click(screen.getByRole("button", { name: /Commit import/ }));

  expect(await screen.findByText("Already imported (idempotent)")).toBeInTheDocument();
});

it("surfaces the server's mapping validation message verbatim (422)", async () => {
  stubFetch((url, method) => {
    if (method === "POST" && url.includes("/import/upload")) return jsonResponse(UPLOAD_REPORT, 201);
    if (method === "POST" && url.includes("/import/preview")) {
      return jsonResponse(
        { error: { code: "VALIDATION_ERROR", message: "The column mapping is not valid: Required field 'brand' must be mapped.", request_id: "r-1" } },
        422,
      );
    }
    if (url.includes("/imports") && method === "GET") return jsonResponse([]);
    if (url.includes("/categories")) return jsonResponse([CATEGORY]);
    return jsonResponse([SOURCE]);
  });
  renderImport();

  await pickSourceCategoryAndUpload();
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: /Preview/ }));

  expect(await screen.findByRole("alert")).toHaveTextContent(/brand' must be mapped/);
});

it("shows the import history with per-batch counts", async () => {
  stubFetch((url) => {
    if (url.includes("/imports")) return jsonResponse([RUN]);
    if (url.includes("/categories")) return jsonResponse([CATEGORY]);
    if (url.includes("/sources")) return jsonResponse([SOURCE]);
    return jsonResponse([]);
  });
  renderImport();

  expect(await screen.findByText("Import history")).toBeInTheDocument();
  const batchRow = (await screen.findByText(/csv_import/)).closest("tr");
  expect(batchRow?.textContent).toContain("completed"); // status badge
  expect(batchRow?.textContent).toContain("2"); // records_seen
  expect(batchRow?.textContent).toContain("1"); // accepted + rejected counts
});

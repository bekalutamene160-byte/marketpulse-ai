/**
 * Products & Catalogue page (Phase 3, blueprint 13.5 subset).
 *
 * Lists the tenant's products with their current projection (price/availability),
 * filterable by category. "New product" renders a form whose ATTRIBUTE FIELDS are
 * generated from the selected category's schema — the UI side of the ADR-006
 * configuration boundary: a new category changes the form without a code change.
 * Loading, empty and error states are explicit (DoD); create errors surface the
 * server's schema-validation message (422) verbatim.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { Button, TextField } from "../../components/ui/Controls";
import {
  Card,
  EmptyState,
  ErrorState,
  ListLimitNote,
  PageHeader,
  StatusBadge,
} from "../../components/ui/Feedback";
import { SourceLink } from "../../components/research";
import { AISummaryCard } from "../../components/AISummaryCard";
import { pushToast, SkeletonCards } from "../../components/ui/Advanced";
import { StatCard } from "../../components/ui/Wow";
import { catalogueApi, type CategoryDefinition, type CreateProductInput, type Product } from "../../lib/api";
import { formatDateTime, formatMoney, messageOf } from "../../lib/format";
import { downloadCsv } from "../../lib/export";

/**
 * v10.3 watchlist (the Prisync/Price2Spy staple): a lightweight, local
 * star-list of products the owner cares about most. Deliberately
 * localStorage-backed — it is a personal lens over the shared catalogue, not
 * a shared record, so no API surface changes and nothing else breaks.
 */
const WATCHLIST_KEY = "mp-watchlist";

function readWatchlist(): string[] {
  try {
    const raw = window.localStorage.getItem(WATCHLIST_KEY);
    const parsed: unknown = raw === null ? [] : JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

function WatchlistStar({
  productId,
  active,
  onToggle,
}: {
  productId: string;
  active: boolean;
  onToggle: (productId: string) => void;
}) {
  return (
    <button
      type="button"
      className={`mp-star ${active ? "is-active" : ""}`}
      aria-pressed={active}
      aria-label={active ? "Remove from watchlist" : "Add to watchlist"}
      title={active ? "Remove from watchlist" : "Add to watchlist"}
      onClick={() => { onToggle(productId); }}
    >
      <svg width="15" height="15" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.8" fill="none" aria-hidden="true">
        <path d="M12 3.6l2.5 5.2 5.7.8-4.1 4 1 5.7-5.1-2.7-5.1 2.7 1-5.7-4.1-4 5.7-.8z" strokeLinejoin="round" />
      </svg>
    </button>
  );
}

/** Safe text form of an attribute value (objects render as JSON, never "[object Object]"). */
function displayValue(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (value === null || value === undefined) return "";
  return JSON.stringify(value);
}

function availabilityTone(status: string | null): "ok" | "warn" | "error" | "info" {
  if (status === "in_stock") return "ok";
  if (status === "out_of_stock") return "error";
  if (status === "preorder") return "warn";
  return "info"; // null/unknown: honest "no data yet", not a stock claim
}

function priceLabel(product: Product): string {
  if (product.current_price === null || product.current_currency === null) return "—";
  return formatMoney(Number(product.current_price), product.current_currency);
}

function AttributeField({
  name,
  spec,
  required,
  value,
  onChange,
}: {
  name: string;
  spec: { type: string; label?: string; enum?: unknown[]; nullable?: boolean };
  required: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  const label = `${spec.label ?? name}${required ? " *" : ""}${spec.nullable === true ? " (optional)" : ""}`;
  const id = `attr-${name}`;
  if (spec.enum !== undefined && Array.isArray(spec.enum)) {
    return (
      <div className="flex flex-col gap-1">
        <label htmlFor={id} className="text-sm font-medium text-ink-200">
          {label}
        </label>
        <select
          id={id}
          className="rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-50"
          value={displayValue(value)}
          onChange={(event) => { onChange(event.target.value === "" ? null : event.target.value); }}
        >
          <option value="">—</option>
          {spec.enum.map((option) => (
            <option key={String(option)} value={String(option)}>
              {String(option)}
            </option>
          ))}
        </select>
      </div>
    );
  }
  if (spec.type === "boolean") {
    return (
      <label htmlFor={id} className="flex items-center gap-2 text-sm text-ink-200">
        <input
          id={id}
          type="checkbox"
          checked={value === true}
          onChange={(event) => { onChange(event.target.checked); }}
        />
        {label}
      </label>
    );
  }
  const inputType = spec.type === "integer" || spec.type === "number" ? "number" : "text";
  return (
    <TextField
      id={id}
      label={label}
      type={inputType}
      step={spec.type === "number" ? "0.1" : undefined}
      value={displayValue(value)}
      onChange={(event) => {
        const raw = event.target.value;
        if (raw === "") { onChange(null); return; }
        if (inputType === "number") {
          const parsed = Number(raw);
          // Keep garbage client-side instead of sending it to the validator.
          onChange(Number.isNaN(parsed) ? raw : parsed); return;
        }
        onChange(raw);
      }}
    />
  );
}

function NewProductForm({
  categories,
  onDone,
}: {
  categories: CategoryDefinition[];
  onDone: () => void;
}) {
  const queryClient = useQueryClient();
  const [categoryId, setCategoryId] = useState<string>("");
  const [displayName, setDisplayName] = useState("");
  const [brand, setBrand] = useState("");
  const [canonicalModel, setCanonicalModel] = useState("");
  const [attributeValues, setAttributeValues] = useState<Record<string, unknown>>({});
  const [serverMessage, setServerMessage] = useState<string | null>(null);

  const selected = categories.find((c) => c.id === categoryId) ?? null;
  const requiredAttributes = selected?.attributes_schema.required ?? [];

  const create = useMutation({
    mutationFn: () => {
      const input: CreateProductInput = {
        category_id: categoryId,
        display_name: displayName,
        brand,
        attributes: cleanedAttributes,
      };
      // exactOptionalPropertyTypes: absent means unset, never explicit undefined.
      if (canonicalModel !== "") input.canonical_model = canonicalModel;
      return catalogueApi.createProduct(input);
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["products"] });
      setServerMessage(null);
      setDisplayName("");
      setBrand("");
      setCanonicalModel("");
      setAttributeValues({});
      onDone();
    },
    onError: (error: unknown) => {
      setServerMessage(messageOf(error));
    },
  });

  const submitDisabled =
    categoryId === "" || displayName.trim() === "" || brand.trim() === "" || create.isPending;

  // Untouched optional fields (null/empty) are OMITTED, not sent: an absent value
  // is not the same as an explicit null, and the schema validator treats them
  // differently (nullable attributes accept null; plain types reject it).
  const cleanedAttributes = Object.fromEntries(
    Object.entries(attributeValues).filter(
      ([, value]) => value !== null && value !== undefined && value !== "",
    ),
  );

  return (
    <Card className="mb-6">
      <h2 className="text-lg font-semibold text-ink-50">New product</h2>
      <form
        className="mt-3 flex flex-col gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          if (!submitDisabled) create.mutate();
        }}
        noValidate
      >
        <div className="flex flex-col gap-1">
          <label htmlFor="new-product-category" className="text-sm font-medium text-ink-200">
            Category *
          </label>
          <select
            id="new-product-category"
            className="rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-50"
            value={categoryId}
            onChange={(event) => {
              setCategoryId(event.target.value);
              setAttributeValues({});
            }}
          >
            <option value="">Choose a category…</option>
            {categories.map((category) => (
              <option key={category.id} value={category.id}>
                {category.display_name}
              </option>
            ))}
          </select>
        </div>
        <TextField
          id="new-product-name"
          label="Product name *"
          value={displayName}
          onChange={(event) => { setDisplayName(event.target.value); }}
        />
        <TextField
          id="new-product-brand"
          label="Brand *"
          value={brand}
          onChange={(event) => { setBrand(event.target.value); }}
        />
        <TextField
          id="new-product-model"
          label="Model"
          value={canonicalModel}
          onChange={(event) => { setCanonicalModel(event.target.value); }}
        />

        {selected !== null && (
          <fieldset className="flex flex-col gap-3 rounded-md border border-navy-700 p-3">
            <legend className="px-1 text-xs uppercase tracking-wide text-ink-400">
              {selected.display_name} attributes (schema v{selected.schema_version})
            </legend>
            {Object.entries(selected.attributes_schema.properties).map(([name, spec]) => (
              <AttributeField
                key={name}
                name={name}
                spec={spec}
                required={requiredAttributes.includes(name)}
                value={attributeValues[name]}
                onChange={(value) => { setAttributeValues((previous) => ({ ...previous, [name]: value })); }
                }
              />
            ))}
          </fieldset>
        )}

        {serverMessage !== null && (
          <p
            role="alert"
            className="rounded-md border border-status-error/40 px-3 py-2 text-sm text-status-error"
          >
            {serverMessage}
          </p>
        )}

        <div className="flex gap-2">
          <Button type="submit" disabled={submitDisabled}>
            {create.isPending ? "Creating…" : "Create product"}
          </Button>
          <Button variant="ghost" onClick={onDone}>
            Cancel
          </Button>
        </div>
      </form>
    </Card>
  );
}

/**
 * v7: the demo guide's step 2 ("Catalogue -> create a category") previously had
 * NO matching UI - categories could only arrive via import or the API, which
 * made the documented demo path impossible from the browser. This form fixes
 * that gap: display name + slug (+ optional required attribute names), posting
 * through the SAME createCategory endpoint the API always exposed.
 */
function NewCategoryForm({ onDone }: { onDone: () => void }) {
  const queryClient = useQueryClient();
  const [displayName, setDisplayName] = useState("");
  const [slug, setSlug] = useState("");
  const [requiredRaw, setRequiredRaw] = useState("");
  const [serverMessage, setServerMessage] = useState<string | null>(null);

  // Slug auto-derives from the name until the user edits it by hand.
  const [slugTouched, setSlugTouched] = useState(false);
  const derivedSlug = slugTouched ? slug : displayName.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");

  const create = useMutation({
    mutationFn: () =>
      catalogueApi.createCategory({
        slug: derivedSlug,
        display_name: displayName.trim(),
        attributes_schema: {},
        required: requiredRaw
          .split(",")
          .map((part) => part.trim())
          .filter((part) => part !== ""),
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["categories"] });
      setServerMessage(null);
      setDisplayName("");
      setSlug("");
      setSlugTouched(false);
      setRequiredRaw("");
      onDone();
    },
    onError: (error: unknown) => {
      setServerMessage(messageOf(error));
    },
  });

  const submitDisabled = displayName.trim() === "" || derivedSlug.trim() === "" || create.isPending;

  return (
    <Card className="mb-6">
      <h2 className="text-lg font-semibold text-ink-50">New category</h2>
      <form
        className="grid gap-3 sm:grid-cols-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (!submitDisabled) create.mutate();
        }}
      >
        <TextField
          id="category-display-name"
          label="Display name"
          value={displayName}
          onChange={(event) => { setDisplayName(event.target.value); }}
          required
        />
        <TextField
          id="category-slug"
          label="Slug"
          value={derivedSlug}
          onChange={(event) => { setSlugTouched(true); setSlug(event.target.value); }}
          required
        />
        <div className="sm:col-span-2">
          <TextField
            id="category-required"
            label="Required attributes (comma-separated, optional)"
            value={requiredRaw}
            onChange={(event) => { setRequiredRaw(event.target.value); }}
          />
        </div>
        {serverMessage !== null ? (
          <p role="alert" className="sm:col-span-2 rounded-md border border-rose-800 bg-rose-900/30 px-3 py-2 text-sm text-rose-200">
            {serverMessage}
          </p>
        ) : null}
        <div className="sm:col-span-2">
          <Button type="submit" disabled={submitDisabled}>
            {create.isPending ? "Creating…" : "Create category"}
          </Button>
        </div>
      </form>
    </Card>
  );
}

export function CataloguePage() {
  const [filterSlug, setFilterSlug] = useState<string>("");
  const [nameFilter, setNameFilter] = useState("");
  const [formOpen, setFormOpen] = useState(false);
  const [categoryFormOpen, setCategoryFormOpen] = useState(false);
  // v10.3 watchlist state (localStorage-backed; see WatchlistStar)
  const [watchlist, setWatchlist] = useState<string[]>(readWatchlist);
  const [watchlistOnly, setWatchlistOnly] = useState(false);

  function toggleWatch(productId: string) {
    setWatchlist((previous) => {
      const next = previous.includes(productId)
        ? previous.filter((id) => id !== productId)
        : [...previous, productId];
      try {
        window.localStorage.setItem(WATCHLIST_KEY, JSON.stringify(next));
      } catch {
        // storage unavailable (private mode): the star still works for this visit
      }
      return next;
    });
  }

  const categories = useQuery({
    queryKey: ["categories"],
    queryFn: ({ signal }) => catalogueApi.categories(signal),
  });
  const products = useQuery({
    queryKey: ["products", filterSlug],
    queryFn: ({ signal }) => {
      // exactOptionalPropertyTypes: an absent filter is not an undefined one.
      const params: { category_slug?: string; limit: number } = { limit: 50 };
      if (filterSlug !== "") params.category_slug = filterSlug;
      return catalogueApi.products(params, signal);
    },
  });

  const loadedCategories = categories.data ?? [];
  const categoryById = new Map(loadedCategories.map((c) => [c.id, c] as const));
  const productItems = products.data?.items ?? [];
  // Client-side name search over the loaded page (server filter stays category-based).
  const visibleProducts = nameFilter.trim() === ""
    ? productItems
    : productItems.filter((product) =>
        `${product.display_name} ${product.brand}`.toLowerCase().includes(nameFilter.trim().toLowerCase()),
      );
  // v10.3: the watchlist lens narrows what is already visible (filters still apply).
  const surfacedProducts = watchlistOnly && watchlist.length > 0
    ? visibleProducts.filter((product) => watchlist.includes(product.id))
    : visibleProducts;

  function exportVisible() {
    const rows = surfacedProducts.map((product) => ({
      product: product.display_name,
      brand: product.brand,
      category: categoryById.get(product.category_id)?.display_name ?? "",
      price: product.current_price,
      currency: product.current_currency ?? "",
      availability: product.current_availability ?? "",
      last_observed: product.last_observed_at,
      watched: watchlist.includes(product.id) ? "yes" : "no",
    }));
    const count = downloadCsv(
      `marketpulse-catalogue-${new Date().toISOString().slice(0, 10)}.csv`,
      [
        { header: "Product", value: (row) => row.product },
        { header: "Brand", value: (row) => row.brand },
        { header: "Category", value: (row) => row.category },
        { header: "Current price", value: (row) => row.price },
        { header: "Currency", value: (row) => row.currency },
        { header: "Availability", value: (row) => row.availability },
        { header: "Last observed", value: (row) => row.last_observed },
        { header: "Watchlist", value: (row) => row.watched },
      ],
      rows,
    );
    pushToast(
      count === 0
        ? { title: "Nothing to export", description: "No products match the current filters.", tone: "info" }
        : { title: `Catalogue exported (${String(count)} rows)`, description: "The CSV download has started.", tone: "ok" },
    );
  }

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Products & Catalogue"
        subtitle="Every product in the workspace, its latest observed price, and where it was last seen."
      />
      <AISummaryCard page="catalogue" title="Catalogue" payload={categories.data ?? null} />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Products" value={products.data?.total ?? 0} tone="gold" sub={`${String(loadedCategories.length)} categories configured`} />
        <StatCard label="Shown on this page" value={productItems.length} tone="info" sub="refine filters to narrow the list" />
        <StatCard label="Categories" value={loadedCategories.length} tone="ok" sub="each with its own attribute schema" />
        <StatCard label="Required attribute rules" value={loadedCategories.reduce((sum, c) => sum + (c.attributes_schema.required?.length ?? 0), 0)} tone="warn" sub="validation rules across all schemas" />
      </div>

      {formOpen && loadedCategories.length > 0 && (
        <NewProductForm categories={loadedCategories} onDone={() => { setFormOpen(false); }} />
      )}

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <label htmlFor="product-name-filter" className="text-sm text-ink-400">
          Search
        </label>
        <input
          id="product-name-filter"
          className="rounded-md border border-navy-600 bg-navy-800 px-3 py-1.5 text-sm text-ink-50 placeholder:text-ink-500"
          value={nameFilter}
          onChange={(event) => { setNameFilter(event.target.value); }}
          placeholder="Name or brand…"
          aria-label="Search products by name or brand"
        />
        <label htmlFor="category-filter" className="text-sm text-ink-400">
          Category
        </label>
        <select
          id="category-filter"
          className="rounded-md border border-navy-600 bg-navy-800 px-3 py-1.5 text-sm text-ink-50"
          value={filterSlug}
          onChange={(event) => { setFilterSlug(event.target.value); }}
        >
          <option value="">All</option>
          {loadedCategories.map((category) => (
            <option key={category.id} value={category.slug}>
              {category.display_name}
            </option>
          ))}
        </select>
        <Button
          variant="secondary"
          onClick={() => { setCategoryFormOpen((open) => !open); }}
          aria-expanded={categoryFormOpen}
        >
          {categoryFormOpen ? "Close category form" : "New category"}
        </Button>
        <Button
          variant="secondary"
          onClick={() => { setFormOpen((open) => !open); }}
          disabled={loadedCategories.length === 0}
          aria-expanded={formOpen}
        >
          {formOpen ? "Close form" : "New product"}
        </Button>
        <Button
          variant="secondary"
          onClick={() => { setWatchlistOnly((only) => !only); }}
          aria-pressed={watchlistOnly}
          disabled={watchlist.length === 0}
          title={watchlist.length === 0 ? "Star a product to build your watchlist" : undefined}
        >
          ★ Watchlist{watchlist.length > 0 ? ` (${String(watchlist.length)})` : ""}
        </Button>
        <Button variant="secondary" onClick={exportVisible} disabled={surfacedProducts.length === 0}>
          Export CSV
        </Button>
        {products.isSuccess && (
          <span className="text-sm text-ink-400" role="status">
            {products.data.total} product{products.data.total === 1 ? "" : "s"}
          </span>
        )}
      </div>

      {categories.isSuccess && loadedCategories.length === 0 && (
        <EmptyState
          title="No categories configured"
          hint="Categories define which attributes products carry. Create the first one with the New category form above, or import a catalogue."
        />
      )}

      {categoryFormOpen ? <NewCategoryForm onDone={() => { setCategoryFormOpen(false); }} /> : null}

      {products.isPending ? (
        <SkeletonCards count={2} />
      ) : products.isError ? (
        <ErrorState message={messageOf(products.error)} onRetry={() => void products.refetch()} />
      ) : products.data.items.length === 0 ? (
        <EmptyState
          title="No products yet"
          hint="Create the first product with the form above, or import a catalogue from the Import page."
        />
      ) : (
        <Card className="overflow-hidden p-0">
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Product catalogue</caption>
            <thead className="bg-navy-850 text-ink-400">
              <tr>
                <th scope="col" className="w-8 px-2 py-2 font-medium" aria-label="Watchlist" />
                <th scope="col" className="px-4 py-2 font-medium">Product</th>
                <th scope="col" className="px-4 py-2 font-medium">Category</th>
                <th scope="col" className="px-4 py-2 font-medium">Current price</th>
                <th scope="col" className="px-4 py-2 font-medium">Availability</th>
                <th scope="col" className="px-4 py-2 font-medium">Last observed</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-navy-700">
              {surfacedProducts.map((product) => (
                <tr key={product.id} className="hover:bg-navy-850">
                  <td className="px-2 py-2">
                    <WatchlistStar productId={product.id} active={watchlist.includes(product.id)} onToggle={toggleWatch} />
                  </td>
                  <td className="px-4 py-2">
                    <Link
                      to={`/catalogue/${product.id}`}
                      className="text-gold-400 underline-offset-2 hover:underline"
                    >
                      {product.display_name}
                    </Link>
                    <span className="block text-xs text-ink-400">{product.brand}</span>
                    {product.canonical_url ? <span className="mt-1 inline-flex"><SourceLink href={product.canonical_url}>original product page</SourceLink></span> : null}
                  </td>
                  <td className="px-4 py-2 text-ink-200">
                    {categoryById.get(product.category_id)?.display_name ?? "—"}
                  </td>
                  <td className="px-4 py-2 text-ink-50">{priceLabel(product)}</td>
                  <td className="px-4 py-2">
                    <StatusBadge
                      tone={availabilityTone(product.current_availability)}
                      label={product.current_availability ?? "unknown"}
                    />
                  </td>
                  <td className="px-4 py-2 text-ink-400">{formatDateTime(product.last_observed_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
      {products.isSuccess && (
        <ListLimitNote shown={products.data.items.length} total={products.data.total} noun="products" />
      )}
    </div>
  );
}

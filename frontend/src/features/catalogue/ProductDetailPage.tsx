/**
 * Product detail (Phase 3, blueprint 13.5 subset): category-aware attributes, the
 * current projection, and the APPEND-ONLY observation history (ADR-005/FR-025).
 *
 * "Record observation" demonstrates the history contract in the UI: every save
 * adds a history row and replaces only the replaceable current projection — the
 * previous values stay in the table above it. Sources are the provenance roots;
 * a manual source can be added inline (owner/admin, server-enforced).
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import { Button, TextField } from "../../components/ui/Controls";
import { SourceLink } from "../../components/research";
import { AISummaryCard } from "../../components/AISummaryCard";
import { Card, EmptyState, ErrorState, PageHeader, StatusBadge } from "../../components/ui/Feedback";
import { ApiError, catalogueApi, type RecordObservationInput } from "../../lib/api";

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong.";
}

function availabilityTone(status: string | null): "ok" | "warn" | "error" | "info" {
  if (status === "in_stock") return "ok";
  if (status === "out_of_stock") return "error";
  if (status === "preorder") return "warn";
  return "info";
}

function RecordObservationForm({ productId }: { productId: string }) {
  const queryClient = useQueryClient();
  const [sourceId, setSourceId] = useState("");
  const [newSourceName, setNewSourceName] = useState("");
  const [price, setPrice] = useState("");
  const [currency, setCurrency] = useState("");
  const [availability, setAvailability] = useState("");
  const [serverMessage, setServerMessage] = useState<string | null>(null);

  const sources = useQuery({
    queryKey: ["sources"],
    queryFn: ({ signal }) => catalogueApi.sources(signal),
  });

  const createSource = useMutation({
    mutationFn: () => catalogueApi.createSource({ name: newSourceName, source_type: "manual" }),
    onSuccess: async (source) => {
      await queryClient.invalidateQueries({ queryKey: ["sources"] });
      setSourceId(source.id);
      setNewSourceName("");
      setServerMessage(null);
    },
    onError: (error: unknown) => {
      setServerMessage(messageOf(error));
    },
  });

  const record = useMutation({
    mutationFn: () => {
      // exactOptionalPropertyTypes: build the body so unset fields are ABSENT.
      const input: RecordObservationInput = { source_id: sourceId, capture_method: "manual" };
      if (price !== "") input.price = price;
      if (currency !== "") input.currency = currency;
      if (availability !== "") input.availability = availability;
      return catalogueApi.recordObservation(productId, input);
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["product", productId] });
      await queryClient.invalidateQueries({ queryKey: ["history", productId] });
      await queryClient.invalidateQueries({ queryKey: ["products"] });
      setPrice("");
      setCurrency("");
      setAvailability("");
      setServerMessage(null);
    },
    onError: (error: unknown) => {
      setServerMessage(messageOf(error));
    },
  });

  const loadedSources = sources.data ?? [];
  const canRecord = sourceId !== "";

  return (
    <Card className="mb-6">
      <h2 className="text-lg font-semibold text-ink-50">Record observation</h2>
      <p className="mt-1 text-sm text-ink-400">
        Every record adds a history row and updates the current projection. History is
        append-only: earlier values are never overwritten.
      </p>
      <form
        className="mt-3 flex flex-col gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          if (canRecord && !record.isPending) record.mutate();
        }}
        noValidate
      >
        {loadedSources.length === 0 ? (
          <div className="flex flex-col gap-2">
            <p className="text-sm text-ink-400">
              Observations cite their source. Add a manual source first:
            </p>
            <div className="flex items-end gap-2">
              <div className="flex-1">
                <TextField
                  id="new-source-name"
                  label="Source name"
                  value={newSourceName}
                  onChange={(event) => { setNewSourceName(event.target.value); }}
                />
              </div>
              <Button
                variant="secondary"
                onClick={() => { if (newSourceName.trim() !== "") { createSource.mutate(); } }}
                disabled={newSourceName.trim() === "" || createSource.isPending}
              >
                {createSource.isPending ? "Adding…" : "Add source"}
              </Button>
            </div>
          </div>
        ) : (
          <div className="flex flex-col gap-1">
            <label htmlFor="observation-source" className="text-sm font-medium text-ink-200">
              Source *
            </label>
            <select
              id="observation-source"
              className="rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-50"
              value={sourceId}
              onChange={(event) => { setSourceId(event.target.value); }}
            >
              <option value="">Choose a source…</option>
              {loadedSources.map((source) => (
                <option key={source.id} value={source.id}>
                  {source.name}
                </option>
              ))}
            </select>
          </div>
        )}

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <TextField
            id="observation-price"
            label="Price"
            type="text"
            inputMode="decimal"
            value={price}
            onChange={(event) => { setPrice(event.target.value); }}
          />
          <TextField
            id="observation-currency"
            label="Currency (ISO 4217)"
            type="text"
            maxLength={3}
            value={currency}
            onChange={(event) => { setCurrency(event.target.value.toUpperCase()); }}
          />
          <div className="flex flex-col gap-1">
            <label htmlFor="observation-availability" className="text-sm font-medium text-ink-200">
              Availability
            </label>
            <select
              id="observation-availability"
              className="rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-50"
              value={availability}
              onChange={(event) => { setAvailability(event.target.value); }}
            >
              <option value="">—</option>
              <option value="in_stock">in stock</option>
              <option value="out_of_stock">out of stock</option>
              <option value="preorder">preorder</option>
              <option value="unknown">unknown</option>
            </select>
          </div>
        </div>

        {serverMessage !== null && (
          <p
            role="alert"
            className="rounded-md border border-status-error/40 px-3 py-2 text-sm text-status-error"
          >
            {serverMessage}
          </p>
        )}

        <Button type="submit" disabled={!canRecord || record.isPending}>
          {record.isPending ? "Recording…" : "Record observation"}
        </Button>
      </form>
    </Card>
  );
}

export function ProductDetailPage() {
  const { productId = "" } = useParams();

  const product = useQuery({
    queryKey: ["product", productId],
    queryFn: ({ signal }) => catalogueApi.product(productId, signal),
    retry: false,
  });
  const history = useQuery({
    queryKey: ["history", productId],
    queryFn: ({ signal }) => catalogueApi.history(productId, { limit: 50 }, signal),
  });
  const categories = useQuery({
    queryKey: ["categories"],
    queryFn: ({ signal }) => catalogueApi.categories(signal),
  });

  if (product.isPending) {
    return (
      <div className="mx-auto max-w-4xl">
        <p role="status">Loading product…</p>
      </div>
    );
  }
  if (product.isError) {
    return (
      <div className="mx-auto max-w-4xl">
        <ErrorState message={messageOf(product.error)} onRetry={() => void product.refetch()} />
      </div>
    );
  }

  const data = product.data;
  const category = (categories.data ?? []).find((c) => c.id === data.category_id);
  const properties = category?.attributes_schema.properties ?? {};

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title={data.display_name}
        subtitle={`${data.brand}${data.canonical_model !== null ? ` · ${data.canonical_model}` : ""}`}
      />
      <AISummaryCard page="product-detail" title="Product detail" payload={product.data} />
      <div className="mb-4 flex flex-wrap items-center gap-3 text-sm text-ink-400">
        <Link to="/catalogue" className="text-gold-300 underline-offset-2 hover:underline">
          ← Back to catalogue
        </Link>
        {data.canonical_url ? <SourceLink href={data.canonical_url}>open product page</SourceLink> : <span className="text-xs text-ink-500">No canonical product URL recorded</span>}
      </div>

      <Card className="mb-6">
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
          <div>
            <p className="text-xs uppercase tracking-wide text-ink-400">Category</p>
            <p className="text-sm text-ink-50">{category?.display_name ?? "—"}</p>
          </div>
          <div>
            <p className="text-xs uppercase tracking-wide text-ink-400">Current price</p>
            <p className="text-sm text-ink-50">
              {data.current_price === null || data.current_currency === null
                ? "—"
                : `${data.current_price} ${data.current_currency}`}
            </p>
          </div>
          <div>
            <p className="text-xs uppercase tracking-wide text-ink-400">Availability</p>
            <StatusBadge
              tone={availabilityTone(data.current_availability)}
              label={data.current_availability ?? "unknown"}
            />
          </div>
          <div>
            <p className="text-xs uppercase tracking-wide text-ink-400">Schema version</p>
            <p className="text-sm text-ink-50">v{data.attributes_schema_version}</p>
          </div>
        </div>
      </Card>

      <Card className="mb-6">
        <h2 className="text-lg font-semibold text-ink-50">
          Attributes {category !== undefined ? `(${category.display_name})` : ""}
        </h2>
        {Object.keys(data.attributes).length === 0 ? (
          <p className="mt-2 text-sm text-ink-400">No category-specific attributes set.</p>
        ) : (
          <dl className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
            {Object.entries(data.attributes).map(([name, value]) => (
              <div key={name} className="rounded-md border border-navy-700 px-3 py-2">
                <dt className="text-xs text-ink-400">
                  {properties[name]?.label ?? name}
                </dt>
                <dd className="text-sm text-ink-50">{String(value)}</dd>
              </div>
            ))}
          </dl>
        )}
      </Card>

      <RecordObservationForm productId={productId} />

      <h2 className="mb-3 text-lg font-semibold text-ink-50">Observation history</h2>
      {history.isPending ? (
        <p role="status">Loading history…</p>
      ) : history.isError ? (
        <ErrorState message={messageOf(history.error)} onRetry={() => void history.refetch()} />
      ) : history.data.items.length === 0 ? (
        <EmptyState title="No observations yet" hint="Record the first observation above." />
      ) : (
        <Card className="overflow-hidden p-0">
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Append-only observation history, newest first</caption>
            <thead className="bg-navy-850 text-ink-400">
              <tr>
                <th scope="col" className="px-4 py-2 font-medium">Observed at</th>
                <th scope="col" className="px-4 py-2 font-medium">Price</th>
                <th scope="col" className="px-4 py-2 font-medium">Availability</th>
                <th scope="col" className="px-4 py-2 font-medium">Method</th>
                <th scope="col" className="px-4 py-2 font-medium">Original source</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-navy-700">
              {history.data.items.map((observation) => (
                <tr key={observation.id} className="hover:bg-navy-850">
                  <td className="px-4 py-2 text-ink-200">
                    {new Date(observation.observed_at).toLocaleString()}
                  </td>
                  <td className="px-4 py-2 text-ink-50">
                    {observation.price === null || observation.currency === null
                      ? "—"
                      : `${observation.price} ${observation.currency}`}
                  </td>
                  <td className="px-4 py-2">
                    <StatusBadge
                      tone={availabilityTone(observation.availability)}
                      label={observation.availability ?? "unknown"}
                    />
                  </td>
                  <td className="px-4 py-2 text-ink-400">{observation.capture_method}</td>
                  <td className="px-4 py-2">{observation.source_url ? <SourceLink href={observation.source_url}>view page</SourceLink> : <span className="text-xs text-ink-500">not recorded</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </div>
  );
}

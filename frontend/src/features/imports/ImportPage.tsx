/**
 * CSV import page (Phase 4, FR-013): upload → column mapping → preview → commit.
 *
 * The flow mirrors the backend's explicit-confirmation contract:
 *  1. Pick a source and the category the file belongs to.
 *  2. Upload the file — the server answers with the columns and sample rows and
 *     stores the raw bytes as evidence (never in relational rows).
 *  3. Map every import field to a CSV column (sensible defaults, always editable).
 *  4. Preview runs the FULL validation without persisting anything: accepted
 *     counts, normalized samples, and every rejected row with its reason.
 *  5. Commit is a separate explicit click. Re-committing the same file + mapping
 *     is idempotent — the server says "duplicate" and nothing changes (8.4).
 *
 * The import history below shows past batches; rejected rows are inspectable via
 * the counts and reasons the API persisted per row.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { Button } from "../../components/ui/Controls";
import { Card, EmptyState, ErrorState, PageHeader, StatusBadge } from "../../components/ui/Feedback";
import { AISummaryCard } from "../../components/AISummaryCard";
import { StatCard } from "../../components/ui/Wow";
import {
  ApiError,
  catalogueApi,
  importApi,
  type ImportCommitResult,
  type ImportPreviewReport,
  type ImportUploadReport,
} from "../../lib/api";

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong.";
}

/** The fixed (non-attribute) fields a CSV column can feed. */
const SCALAR_FIELDS: Array<{ field: string; label: string }> = [
  { field: "display_name", label: "Product name (required)" },
  { field: "brand", label: "Brand (required)" },
  { field: "external_id", label: "External ID (SKU)" },
  { field: "canonical_model", label: "Model" },
  { field: "price", label: "Price" },
  { field: "currency", label: "Currency" },
  { field: "availability", label: "Availability" },
  { field: "manufacturer", label: "Manufacturer" },
  { field: "sku", label: "SKU" },
  { field: "gtin", label: "GTIN" },
  { field: "listing_title", label: "Listing title" },
  { field: "source_url", label: "Product URL" },
];

/** Loose header-to-field guess: "RAM (GB)" matches attribute ram_gb via label. */
function guessColumn(field: string, label: string, columns: string[]): string {
  const needle = label
    .toLowerCase()
    .replace(/[^a-z0-9]/g, "");
  if (needle === "") return "";
  const found = columns.find((column) => {
    const haystack = column.toLowerCase().replace(/[^a-z0-9]/g, "");
    return haystack.includes(needle) || needle.includes(haystack);
  });
  if (found !== undefined) return found;
  // Fall back to the field's own name ("ram_gb" -> "ramgb").
  if (field.startsWith("attributes.")) {
    const name = field.slice("attributes.".length).replace(/[^a-z0-9]/g, "");
    return columns.find((column) => column.toLowerCase().replace(/[^a-z0-9]/g, "").includes(name)) ?? "";
  }
  const own = field.replace(/[^a-z0-9]/g, "");
  return columns.find((column) => column.toLowerCase().replace(/[^a-z0-9]/g, "").includes(own)) ?? "";
}

function MappingSelect({
  idPrefix,
  label,
  value,
  columns,
  onChange,
}: {
  idPrefix: string;
  label: string;
  value: string;
  columns: string[];
  onChange: (column: string) => void;
}) {
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={idPrefix} className="text-sm font-medium text-ink-200">
        {label}
      </label>
      <select
        id={idPrefix}
        className="rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-50"
        value={value}
        onChange={(event) => { onChange(event.target.value); }}
      >
        <option value="">— not imported —</option>
        {columns.map((column) => (
          <option key={column} value={column}>
            {column}
          </option>
        ))}
      </select>
    </div>
  );
}

export function ImportPage() {
  const queryClient = useQueryClient();
  const [sourceId, setSourceId] = useState("");
  const [categorySlug, setCategorySlug] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [upload, setUpload] = useState<ImportUploadReport | null>(null);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [preview, setPreview] = useState<ImportPreviewReport | null>(null);
  const [result, setResult] = useState<ImportCommitResult | null>(null);
  const [stepError, setStepError] = useState<string | null>(null);

  const categories = useQuery({
    queryKey: ["categories"],
    queryFn: ({ signal }) => catalogueApi.categories(signal),
  });
  const sources = useQuery({
    queryKey: ["sources"],
    queryFn: ({ signal }) => catalogueApi.sources(signal),
  });
  const history = useQuery({
    queryKey: ["imports"],
    queryFn: ({ signal }) => importApi.runs(undefined, signal),
  });

  const selectedCategory = (categories.data ?? []).find((c) => c.slug === categorySlug) ?? null;

  /** Mapping fields: the fixed scalars plus this category's attribute properties. */
  const mappingFields = useMemo(() => {
    const attributes = Object.entries(selectedCategory?.attributes_schema.properties ?? {}).map(
      ([name, spec]) => ({ field: `attributes.${name}`, label: spec.label ?? name }),
    );
    return [...SCALAR_FIELDS, ...attributes];
  }, [selectedCategory]);

  function resetFile() {
    setUpload(null);
    setMapping({});
    setPreview(null);
    setResult(null);
    setStepError(null);
  }

  const uploadMutation = useMutation({
    mutationFn: () => {
      if (file === null) throw new Error("No file selected");
      return importApi.upload(sourceId, file.name, file);
    },
    onSuccess: (report) => {
      setUpload(report);
      setPreview(null);
      setResult(null);
      setStepError(null);
      // Prefill the mapping from loose header matches; the owner adjusts.
      const prefilled: Record<string, string> = {};
      for (const { field, label } of mappingFields) {
        prefilled[field] = guessColumn(field, label, report.columns);
      }
      setMapping(prefilled);
    },
    onError: (error: unknown) => { setStepError(messageOf(error)); },
  });

  // v8 integration fix: unmapped optional columns stay "" in the UI selects but
  // are OMITTED from the payload. The domain validator (csv_import.py) treats an
  // empty string as "a column was selected but is bogus", so sending "" made
  // every lean feed (no sku/gtin/currency columns) unmappable — caught live in
  // the Phase 15 browser walkthrough with a real 5-column CSV.
  const mappingPayload = useMemo(
    () => Object.fromEntries(Object.entries(mapping).filter(([, column]) => column !== "")),
    [mapping],
  );

  const previewMutation = useMutation({
    mutationFn: () =>
      importApi.preview(sourceId, {
        evidence_id: upload?.evidence_id ?? "",
        category_slug: categorySlug,
        mapping: mappingPayload,
      }),
    onSuccess: (report) => {
      setPreview(report);
      setResult(null);
      setStepError(null);
    },
    onError: (error: unknown) => { setStepError(messageOf(error)); },
  });

  const commitMutation = useMutation({
    mutationFn: () =>
      importApi.commit(sourceId, {
        evidence_id: upload?.evidence_id ?? "",
        category_slug: categorySlug,
        mapping: mappingPayload,
      }),
    onSuccess: async (commitResult) => {
      setResult(commitResult);
      setPreview(null);
      setStepError(null);
      await queryClient.invalidateQueries({ queryKey: ["imports"] });
      await queryClient.invalidateQueries({ queryKey: ["products"] });
    },
    onError: (error: unknown) => { setStepError(messageOf(error)); },
  });

  const requiredMapped = (mapping["display_name"] ?? "") !== "" && (mapping["brand"] ?? "") !== "";
  const canUpload = sourceId !== "" && file !== null && !uploadMutation.isPending;
  const canPreview = upload !== null && categorySlug !== "" && requiredMapped && !previewMutation.isPending;
  const canCommit = preview !== null && !commitMutation.isPending;

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Import CSV"
        subtitle="Upload a product feed, map its columns, preview every row, then commit."
      />
      <AISummaryCard page="imports" title="Imports" payload={categories.data ?? null} />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Categories ready" value={(categories.data ?? []).length} tone="gold" sub="schemas the importer understands" />
        <StatCard label="Required fields" value={(categories.data ?? []).reduce((sum, c) => sum + (c.attributes_schema.required?.length ?? 0), 0)} tone="ok" sub="every imported row is validated" />
        <StatCard label="Attribute properties" value={(categories.data ?? []).reduce((sum, c) => sum + Object.keys(c.attributes_schema.properties).length, 0)} tone="info" sub="recognized columns per category" />
        <StatCard label="Import method" value="CSV / API" tone="neutral" sub="uploads are validated row by row" />
      </div>

      {/* --- Step 1+2: source, category, file --- */}
      <Card className="mb-6">
        <h2 className="text-lg font-semibold text-ink-50">1. Choose what to import into</h2>
        <div className="mt-3 grid gap-4 sm:grid-cols-2">
          <div className="flex flex-col gap-1">
            <label htmlFor="import-source" className="text-sm font-medium text-ink-200">
              Source
            </label>
            <select
              id="import-source"
              className="rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-50"
              value={sourceId}
              onChange={(event) => { setSourceId(event.target.value); resetFile(); }}
            >
              <option value="">Choose a source…</option>
              {(sources.data ?? []).map((source) => (
                <option key={source.id} value={source.id}>
                  {source.name} ({source.source_type})
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="import-category" className="text-sm font-medium text-ink-200">
              Category (defines the attribute fields)
            </label>
            <select
              id="import-category"
              className="rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-50"
              value={categorySlug}
              onChange={(event) => { setCategorySlug(event.target.value); resetFile(); }}
            >
              <option value="">Choose a category…</option>
              {(categories.data ?? []).map((category) => (
                <option key={category.slug} value={category.slug}>
                  {category.display_name}
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-col gap-1 sm:col-span-2">
            <label htmlFor="import-file" className="text-sm font-medium text-ink-200">
              CSV file (.csv, UTF-8; max 5 MB / 5000 rows)
            </label>
            <div className="flex flex-wrap items-center gap-3">
              <input
                id="import-file"
                type="file"
                accept=".csv,text/csv"
                className="text-sm text-ink-200"
                onChange={(event) => {
                  setFile(event.target.files?.[0] ?? null);
                  resetFile();
                }}
              />
              <Button
                onClick={() => { uploadMutation.mutate(); }}
                disabled={!canUpload}
              >
                {uploadMutation.isPending ? "Uploading…" : "Upload & inspect"}
              </Button>
            </div>
          </div>
        </div>
        {stepError !== null && (
          <p role="alert" className="mt-3 rounded-md border border-status-error/40 px-3 py-2 text-sm text-status-error">
            {stepError}
          </p>
        )}
        {upload !== null && (
          <div className="mt-4 rounded-md border border-navy-700 p-3 text-sm text-ink-200" role="status">
            <p>
              <strong>{upload.filename}</strong> — {upload.row_count} data row
              {upload.row_count === 1 ? "" : "s"}, {upload.columns.length} columns, checksum{" "}
              <code className="text-xs text-ink-400">{upload.checksum_sha256.slice(0, 12)}…</code>
            </p>
            <p className="mt-1 text-xs text-ink-400">
              Sample row: {upload.sample_rows.length > 0 && upload.sample_rows[0] !== undefined
                ? Object.entries(upload.sample_rows[0]).slice(0, 4)
                    .map(([column, value]) => `${column}: ${value}`).join(" · ")
                : "—"}
            </p>
          </div>
        )}
      </Card>

      {/* --- Step 3: column mapping --- */}
      {upload !== null && (
        <Card className="mb-6">
          <h2 className="text-lg font-semibold text-ink-50">2. Map the columns</h2>
          <p className="mt-1 text-sm text-ink-400">
            Every field below maps to one column of the uploaded file. Product name and brand are
            required; attributes follow the selected category's schema.
          </p>
          <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {mappingFields.map(({ field, label }) => (
              <MappingSelect
                key={field}
                idPrefix={`map-${field.replace(".", "-")}`}
                label={label}
                value={mapping[field] ?? ""}
                columns={upload.columns}
                onChange={(column) => {
                  setMapping((previous) => ({ ...previous, [field]: column }));
                  setPreview(null);
                }}
              />
            ))}
          </div>
          <div className="mt-4">
            <Button onClick={() => { previewMutation.mutate(); }} disabled={!canPreview}>
              {previewMutation.isPending ? "Validating…" : "Preview (validate all rows)"}
            </Button>
          </div>
        </Card>
      )}

      {/* --- Step 4: preview report (FR-013) --- */}
      {preview !== null && (
        <Card className="mb-6">
          <h2 className="text-lg font-semibold text-ink-50">3. Preview — nothing is saved yet</h2>
          <div className="mt-2 flex flex-wrap items-center gap-3 text-sm text-ink-200">
            <span>
              {preview.accepted} of {preview.total_rows} row
              {preview.total_rows === 1 ? "" : "s"} would be accepted
            </span>
            {preview.rejected.length > 0 && (
              <StatusBadge
                tone="error"
                label={`${preview.rejected.length.toString()} rejected`}
              />
            )}
          </div>
          {preview.samples.length > 0 && (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-left text-sm">
                <caption className="sr-only">Normalized sample rows</caption>
                <thead className="bg-navy-850 text-ink-400">
                  <tr>
                    <th scope="col" className="px-3 py-1.5 font-medium">Row</th>
                    <th scope="col" className="px-3 py-1.5 font-medium">Product</th>
                    <th scope="col" className="px-3 py-1.5 font-medium">External ID</th>
                    <th scope="col" className="px-3 py-1.5 font-medium">Price</th>
                    <th scope="col" className="px-3 py-1.5 font-medium">Availability</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-navy-700">
                  {preview.samples.map((sample) => (
                    <tr key={sample.row_index}>
                      <td className="px-3 py-1.5 text-ink-400">{sample.row_index}</td>
                      <td className="px-3 py-1.5 text-ink-50">{sample.display_name}</td>
                      <td className="px-3 py-1.5 text-ink-200">{sample.external_id}</td>
                      <td className="px-3 py-1.5 text-ink-50">
                        {sample.price === null ? "—" : `${sample.price} ${sample.currency ?? ""}`}
                      </td>
                      <td className="px-3 py-1.5 text-ink-200">{sample.availability ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {preview.rejected.length > 0 && (
            <div className="mt-3">
              <h3 className="text-sm font-semibold text-status-error">Rejected rows</h3>
              <ul className="mt-1 space-y-1 text-sm text-ink-200">
                {preview.rejected.map((row) => (
                  <li key={row.row_index}>
                    Row {row.row_index}: {row.reason}
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div className="mt-4">
            <Button onClick={() => { commitMutation.mutate(); }} disabled={!canCommit}>
              {commitMutation.isPending ? "Committing…" : "Commit import"}
            </Button>
          </div>
        </Card>
      )}

      {/* --- Commit result --- */}
      {result !== null && (
        <Card
          className={`mb-6 ${result.status === "duplicate" ? "" : "border-status-ok/40"}`}
        >
          <h2 className="text-lg font-semibold text-ink-50">
            {result.status === "duplicate" ? "Already imported (idempotent)" : "Import committed"}
          </h2>
          <p className="mt-1 text-sm text-ink-200" role="status">
            {result.message}
          </p>
        </Card>
      )}

      {/* --- Import history --- */}
      <Card>
        <h2 className="text-lg font-semibold text-ink-50">Import history</h2>
        {history.isPending ? (
          <p role="status" className="mt-2 text-sm text-ink-400">Loading history…</p>
        ) : history.isError ? (
          <ErrorState message={messageOf(history.error)} onRetry={() => void history.refetch()} />
        ) : history.data.length === 0 ? (
          <EmptyState
            title="No imports yet"
            hint="Completed uploads appear here with their accepted and rejected row counts."
          />
        ) : (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <caption className="sr-only">Import batches, newest first</caption>
              <thead className="bg-navy-850 text-ink-400">
                <tr>
                  <th scope="col" className="px-3 py-1.5 font-medium">Batch</th>
                  <th scope="col" className="px-3 py-1.5 font-medium">Status</th>
                  <th scope="col" className="px-3 py-1.5 font-medium">Seen</th>
                  <th scope="col" className="px-3 py-1.5 font-medium">Accepted</th>
                  <th scope="col" className="px-3 py-1.5 font-medium">Rejected</th>
                  <th scope="col" className="px-3 py-1.5 font-medium">Started</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-navy-700">
                {history.data.map((run) => (
                  <tr key={run.id}>
                    <td className="px-3 py-1.5 font-mono text-xs text-ink-200">
                      {run.id.slice(0, 8)}… ({run.run_type})
                    </td>
                    <td className="px-3 py-1.5">
                      <StatusBadge
                        tone={run.status === "completed" ? "ok" : run.status === "failed" ? "error" : "info"}
                        label={run.status}
                      />
                    </td>
                    <td className="px-3 py-1.5 text-ink-200">{run.records_seen}</td>
                    <td className="px-3 py-1.5 text-ink-50">{run.records_accepted}</td>
                    <td className="px-3 py-1.5 text-ink-200">{run.records_rejected}</td>
                    <td className="px-3 py-1.5 text-ink-400">
                      {new Date(run.started_at).toLocaleString()}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}

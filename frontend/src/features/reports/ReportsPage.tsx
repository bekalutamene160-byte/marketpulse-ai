/**
 * The Reports page (Phase 13, §13.1 nav #11, FR-085, §14's Reports routes).
 *
 * Generate a deterministic evidence-backed draft (market_snapshot /
 * price_position / competitor_overview / opportunity_review), read the stored
 * sections with their citations and limitations banner, export the STORED
 * snapshot as Markdown or CSV (the exit gate's "export a report"), and delete
 * a draft (owner/admin; the §11.3 reversible write).
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError, reportsApi, type ReportRow } from "../../lib/api";
import { messageOf } from "../../lib/format";
import { PageIntro, SourceLink } from "../../components/research";
import { AISummaryCard } from "../../components/AISummaryCard";
import { StatCard } from "../../components/ui/Wow";

const KINDS: Array<{ value: string; label: string }> = [
  { value: "market_snapshot", label: "Market snapshot" },
  { value: "price_position", label: "Price position" },
  { value: "competitor_overview", label: "Competitor overview" },
  { value: "opportunity_review", label: "Opportunity review" },
];

function ErrorCard({ error }: { error: unknown }) {
  const apiError = error instanceof ApiError ? error : null;
  return (
    <p role="alert" className="rounded-md border border-rose-800 bg-rose-900/30 px-3 py-2 text-sm text-rose-200">
      {apiError ? `${apiError.code}: ${apiError.message}` : "Something went wrong. Please try again."}
    </p>
  );
}

function SectionTable({ section }: { section: ReportRow["sections"][number] }) {
  const headers = section.rows.length > 0 ? Object.keys(section.rows[0] ?? {}) : [];
  return (
    <section className="rounded-lg border border-navy-700 bg-navy-900/60 p-3">
      <h3 className="text-sm font-semibold text-gold-300">{section.title}</h3>
      {section.rows.length === 0 ? (
        <p className="mt-2 text-xs text-ink-300">No data yet.{section.notes ? ` ${section.notes}` : ""}</p>
      ) : (
        <div className="mt-2 overflow-x-auto">
          <table className="w-full text-left text-xs text-ink-200">
            <caption className="sr-only">{section.title}</caption>
            <thead>
              <tr className="text-ink-300">
                {headers.map((header) => (
                  <th key={header} scope="col" className="pr-3 pb-1 font-medium">
                    {header.replace(/_/g, " ")}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {section.rows.map((row, index) => (
                <tr key={index} className="border-t border-navy-800">
                  {headers.map((header) => (
                    <td key={header} className="pr-3 py-1">
                      {row[header] === null || row[header] === undefined ? "—" : String(row[header])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {section.rows.length > 0 && section.notes ? (
        <p className="mt-2 text-xs text-ink-400">{section.notes}</p>
      ) : null}
    </section>
  );
}

export function ReportsPage() {
  const queryClient = useQueryClient();
  const [kind, setKind] = useState("market_snapshot");
  const [title, setTitle] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const reports = useQuery({ queryKey: ["reports"], queryFn: () => reportsApi.list() });
  const report = useQuery({
    queryKey: ["reports", selected],
    queryFn: () => reportsApi.get(selected as string),
    enabled: selected !== null,
  });

  const generate = useMutation({
    mutationFn: () => reportsApi.generate(kind, title.trim() || `${KINDS.find((k) => k.value === kind)?.label ?? kind} report`),
    onSuccess: (created: ReportRow) => {
      setSelected(created.id);
      setTitle("");
      void queryClient.invalidateQueries({ queryKey: ["reports"] });
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) => reportsApi.remove(id),
    onSuccess: (_data, id: string) => {
      if (selected === id) setSelected(null);
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["reports"] });
    },
    // v9.7.3: a failed delete must not vanish silently — the row stays and the
    // owner sees why (permission, missing draft, provider error).
    onError: (error: unknown) => { setActionError(messageOf(error)); },
  });

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <PageIntro
        title="Market reports"
        subtitle="Generate deterministic, evidence-backed reports from stored market data. Exports preserve the saved snapshot, its citations, and its limitations."
      />
      <AISummaryCard page="reports" title="Reports" payload={reports.data ?? null} />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Saved drafts" value={(reports.data ?? []).length} tone="gold" sub="evidence-backed, citation-complete" />
        <StatCard label="Ready" value={(reports.data ?? []).filter((r) => r.status === "ready").length} tone="ok" sub="generated from stored snapshots" />
        <StatCard label="In progress" value={(reports.data ?? []).filter((r) => r.status !== "ready" && r.status !== "failed").length} tone="info" sub="generation running or queued" />
        <StatCard label="Failed" value={(reports.data ?? []).filter((r) => r.status === "failed").length} tone={(reports.data ?? []).some((r) => r.status === "failed") ? "fail" : "ok"} sub="shown with their error reasons" />
      </div>

      <section className="rounded-lg border border-navy-700 bg-navy-900/60 p-3">
        <h2 className="text-sm font-semibold text-ink-100">Generate a report draft</h2>
        <div className="mt-2 flex flex-col gap-2 sm:flex-row">
          <label className="text-xs text-ink-300">
            Kind
            <select
              aria-label="Report kind"
              className="mt-1 block rounded-md border border-navy-600 bg-navy-800 px-2 py-2 text-sm text-ink-50"
              value={kind}
              onChange={(event) => {
                setKind(event.target.value);
              }}
            >
              {KINDS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <label className="flex-1 text-xs text-ink-300">
            Title
            <input
              aria-label="Report title"
              className="mt-1 block w-full rounded-md border border-navy-600 bg-navy-800 px-2 py-2 text-sm text-ink-50"
              placeholder="e.g. November market snapshot"
              value={title}
              onChange={(event) => {
                setTitle(event.target.value);
              }}
            />
          </label>
          <button
            type="button"
            className="self-end rounded-md border border-gold-500 px-3 py-2 text-sm text-gold-300 hover:bg-navy-800 disabled:opacity-60"
            disabled={generate.isPending}
            onClick={() => {
              generate.mutate();
            }}
          >
            {generate.isPending ? "Generating…" : "Generate draft"}
          </button>
        </div>
        {generate.isError ? <div className="mt-2"><ErrorCard error={generate.error} /></div> : null}
      </section>

      {reports.isError ? <ErrorCard error={reports.error} /> : null}
      {remove.isError && actionError !== null ? (
        <p role="alert" className="rounded-md border border-rose-800 bg-rose-900/30 px-3 py-2 text-sm text-rose-200">
          The report could not be deleted: {actionError}
        </p>
      ) : null}

      <section className="rounded-lg border border-navy-700 bg-navy-900/60 p-3">
        <h2 className="text-sm font-semibold text-ink-100">Drafts</h2>
        {reports.isLoading ? (
          <p className="mt-2 text-sm text-ink-300">Loading reports…</p>
        ) : (reports.data ?? []).length === 0 ? (
          <p className="mt-2 text-sm text-ink-300">No reports yet — generate one above.</p>
        ) : (
          <ul className="mt-2 divide-y divide-navy-800">
            {(reports.data ?? []).map((row) => (
              <li key={row.id} className="flex flex-wrap items-center gap-2 py-2 text-sm">
                <button
                  type="button"
                  className={
                    selected === row.id
                      ? "font-semibold text-gold-300"
                      : "text-ink-200 hover:text-ink-50"
                  }
                  onClick={() => {
                    setSelected(row.id);
                  }}
                >
                  {row.title}
                </button>
                <span className="rounded bg-navy-800 px-2 py-0.5 text-[11px] uppercase text-ink-300">
                  {row.kind.replace(/_/g, " ")}
                </span>
                <span className="text-xs text-ink-400">
                  v{row.report_version} · generated {row.generated_at.slice(0, 16).replace("T", " ")}
                </span>
                <span className="ml-auto flex gap-2">
                  <a
                    className="rounded border border-navy-600 px-2 py-1 text-xs text-ink-200 hover:bg-navy-800"
                    href={reportsApi.exportUrl(row.id, "markdown")}
                    download
                  >
                    Export .md
                  </a>
                  <a
                    className="rounded border border-navy-600 px-2 py-1 text-xs text-ink-200 hover:bg-navy-800"
                    href={reportsApi.exportUrl(row.id, "csv")}
                    download
                  >
                    Export .csv
                  </a>
                  <button
                    type="button"
                    className="rounded border border-rose-900 px-2 py-1 text-xs text-rose-300 hover:bg-navy-800 disabled:opacity-60"
                    disabled={remove.isPending}
                    onClick={() => {
                      remove.mutate(row.id);
                    }}
                  >
                    Delete
                  </button>
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      {selected !== null && report.data ? (
        <section className="space-y-3">
          <p className="rounded-md border border-amber-800/60 bg-amber-900/20 px-3 py-2 text-xs text-amber-200">
            <strong className="font-semibold">Limitations.</strong> {report.data.limitations}
          </p>
          {report.data.sections.map((section) => (
            <SectionTable key={section.title} section={section} />
          ))}
          {report.data.citations.length > 0 ? (
            <section className="rounded-lg border border-navy-700 bg-navy-900/60 p-3">
              <h3 className="text-sm font-semibold text-gold-300">Evidence references</h3>
              <ul className="mt-2 space-y-1 text-xs text-ink-200">
                {report.data.citations.map((citation) => (
                  <li key={citation.entity_id}>
                    [{citation.entity_type}] {citation.label} — id {citation.entity_id}
                    {citation.observed_at ? ` (observed ${citation.observed_at.slice(0, 10)})` : ""}
                    {citation.url ? <span className="ml-2 inline-flex"><SourceLink href={citation.url}>open source</SourceLink></span> : <span className="ml-2 text-ink-500">no original URL recorded</span>}
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
        </section>
      ) : null}
    </div>
  );
}

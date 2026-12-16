/**
 * Price Intelligence page (Phase 8, blueprint 13.4): the comparison table, the
 * match review queue, and the price-history chart. The honesty rules are the
 * page's spine: aggregates always show sample count + freshness; the history
 * chart carries ONE currency and ONE variant (the API refuses mixed series);
 * an ambiguous match waits in the review queue instead of pretending.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ChartCard, PriceHistoryLineChart, StatCard } from "../../components/ui/Wow";
import { PageIntro, SourceLink } from "../../components/research";
import { AISummaryCard } from "../../components/AISummaryCard";
import { DeltaBadge, pushToast, SkeletonCards } from "../../components/ui/Advanced";
import {
  catalogueApi,
  matchingApi,
  priceApi,
  type HistoryResponse,
  type SummaryRow,
} from "../../lib/api";
import { formatDate, formatMoney, messageOf } from "../../lib/format";
import { downloadCsv } from "../../lib/export";

function percentText(value: string | null): string {
  if (value === null) return "n/a";
  const number = Number(value);
  if (!Number.isFinite(number)) return "n/a";
  return `${number >= 0 ? "+" : ""}${number.toFixed(1)}%`;
}

function moneyText(value: string | null, currency: string | null): string {
  if (value === null || currency === null) return "n/a";
  return formatMoney(Number(value), currency);
}

function uniqueSourceRows(history: HistoryResponse): Array<{ id: string; name: string; url: string | null }> {
  const sources = new Map<string, { id: string; name: string; url: string | null }>();
  [...history.customer_series, ...history.competitor_series].forEach((point) => {
    sources.set(point.source_id, {
      id: point.source_id,
      name: point.source_name ?? "Market source",
      url: point.source_url,
    });
  });
  return [...sources.values()];
}

/** A single-bucket line chart (inline SVG; one currency, one variant). */
function HistoryChart({ history }: { history: HistoryResponse }) {
  // v8: the recharts upgrade of the old hand-rolled SVG — same REAL series
  // (customer vs competitor), now interactive with tooltips and axes.
  const byTime = new Map<number, { label: string; customer: number | null; competitor: number | null }>();
  const put = (row: { observed_at: string; price: string }, side: "customer" | "competitor") => {
    const time = new Date(row.observed_at).getTime();
    const existing = byTime.get(time) ?? {
      label: new Date(row.observed_at).toLocaleString([], {
        month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit",
      }),
      customer: null,
      competitor: null,
    };
    existing[side] = Number(row.price);
    byTime.set(time, existing);
  };
  history.customer_series.forEach((p) => { put(p, "customer"); });
  history.competitor_series.forEach((p) => { put(p, "competitor"); });
  const data = [...byTime.entries()]
    .sort(([a], [b]) => a - b)
    .map(([, row]) => row);
  if (data.length < 2) {
    return <p className="text-xs text-ink-300">Not enough points in this bucket for a chart.</p>;
  }
  return (
    <div className="w-full max-w-3xl" role="img" aria-label="Price history">
      <ChartCard title="Price history" subtitle="Our price vs competitor observations in this bucket" height={260}>
        <PriceHistoryLineChart data={data} />
      </ChartCard>
    </div>
  );
}
export function PriceIntelligencePage() {
  const queryClient = useQueryClient();
  const [currency, setCurrency] = useState("USD");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const categories = useQuery({ queryKey: ["categories"], queryFn: () => catalogueApi.categories() });
  const summary = useQuery({ queryKey: ["price-summary"], queryFn: () => priceApi.summary() });
  const queue = useQuery({ queryKey: ["match-queue"], queryFn: () => matchingApi.reviewQueue() });
  const comparable = useQuery({
    queryKey: ["comparable", selectedId],
    queryFn: () => priceApi.comparableSet(selectedId ?? ""),
    enabled: selectedId !== null,
  });
  const history = useQuery({
    queryKey: ["history", selectedId, currency],
    queryFn: () =>
      priceApi.history(selectedId ?? "", { currency }),
    enabled: selectedId !== null,
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["match-queue"] });
    void queryClient.invalidateQueries({ queryKey: ["price-summary"] });
    void queryClient.invalidateQueries({ queryKey: ["comparable", selectedId] });
  };

  const confirm = useMutation({
    mutationFn: (matchId: string) => matchingApi.confirm(matchId),
    onSuccess: () => {
      setActionError(null);
      invalidate();
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });
  const reject = useMutation({
    mutationFn: (matchId: string) => matchingApi.reject(matchId),
    onSuccess: () => {
      setActionError(null);
      invalidate();
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const inputClass =
    "rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-100";
  const buttonClass =
    "rounded-md border border-navy-600 px-3 py-1.5 text-sm text-ink-100 hover:bg-navy-800 disabled:opacity-50";

  const rows = summary.data ?? [];

  // v9.7.3: the currency picker follows the DATA. The old hardcoded
  // USD/ETB/EUR list made any other workspace currency invisible.
  const dataCurrencies = rows.flatMap((row) => [
    row.position.currency,
    ...row.buckets.map((bucket) => bucket.currency),
  ]);
  const currencyOptions = [
    ...new Set(["USD", ...(dataCurrencies.filter((code): code is string => code !== null))]),
  ].sort();

  /** v10.3: hand the comparison table to the owner as CSV (real rows only). */
  function exportSummary() {
    const count = downloadCsv(
      `marketpulse-price-intelligence-${new Date().toISOString().slice(0, 10)}.csv`,
      [
        { header: "Product", value: (row: SummaryRow) => row.product_name },
        { header: "Your price", value: (row: SummaryRow) => row.position.customer_price ?? "" },
        { header: "Currency", value: (row: SummaryRow) => row.position.currency ?? "" },
        {
          header: "Competitor range",
          value: (row: SummaryRow) =>
            row.buckets
              .map((bucket) => `${bucket.currency} ${Number(bucket.minimum).toFixed(2)}-${Number(bucket.maximum).toFixed(2)}`)
              .join(" | "),
        },
        {
          header: "Absolute vs median",
          value: (row: SummaryRow) => (row.position.comparable ? row.position.absolute_to_median ?? "" : ""),
        },
        {
          header: "Percent vs median",
          value: (row: SummaryRow) => (row.position.comparable ? row.position.percent_to_median ?? "" : ""),
        },
        {
          header: "Samples",
          value: (row: SummaryRow) => row.buckets.reduce((total, bucket) => total + bucket.sample_count, 0),
        },
        { header: "Match confidence", value: (row: SummaryRow) => row.match_confidence ?? "" },
      ],
      rows,
    );
    pushToast(
      count === 0
        ? { title: "Nothing to export", description: "The comparison table has no rows yet.", tone: "info" }
        : { title: `Price intelligence exported (${String(count)} rows)`, description: "The CSV download has started.", tone: "ok" },
    );
  }

  return (
    <div className="flex flex-col gap-6">
      <PageIntro
        title="Local price intelligence"
        subtitle="Compare confirmed, like-for-like competitor observations by currency and product variant. Every range keeps its sample size, freshness, and provenance visible."
      />
      <AISummaryCard page="price-intelligence" title="Price intelligence" payload={categories.data ?? null} />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Products priced" value={rows.length} tone="gold" sub="your products with comparable data" />
        <StatCard
          label="Comparably priced"
          value={rows.filter((row) => row.position.comparable).length}
          tone="ok"
          sub="like-for-like matches confirmed"
        />
        <StatCard
          label="Awaiting matches"
          value={rows.filter((row) => !row.position.comparable).length}
          tone="warn"
          sub="review the match queue below"
        />
        <StatCard
          label="Currencies"
          value={currencyOptions.filter((c) => c !== "").length}
          tone="info"
          sub="observed across competitor listings"
        />
      </div>

      {actionError !== null ? (
        <p role="alert" className="rounded-md border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">
          {actionError}
        </p>
      ) : null}

      <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Match review queue">
        <h2 className="text-sm font-semibold text-ink-100">Match review queue</h2>
        <p className="mt-1 text-xs text-ink-300">
          Ambiguous candidates wait here — a confirmed match feeds the comparable prices below.
        </p>
        {queue.isLoading ? (
          <p className="mt-3 text-sm text-ink-300">Loading…</p>
        ) : (
          <ul className="mt-3 flex flex-col gap-2">
            {(queue.data ?? []).map((item) => (
              <li
                key={item.match.id}
                className="flex flex-col gap-2 rounded-md border border-navy-700 p-3 md:flex-row md:items-center md:justify-between"
              >
                <div className="min-w-0">
                  <p className="truncate text-sm text-ink-100">{item.listing_title}</p>
                  <p className="text-xs text-ink-300">
                    → {item.product_name} · {item.match.match_type} · score {item.match.score}
                    {item.match.conflicts.length > 0
                      ? ` · conflicts: ${item.match.conflicts.join(", ")}`
                      : ""}
                  </p>
                </div>
                <div className="flex gap-2">
                  <button
                    type="button"
                    className={buttonClass}
                    onClick={() => { confirm.mutate(item.match.id); }}
                  >
                    Confirm
                  </button>
                  <button
                    type="button"
                    className={buttonClass}
                    onClick={() => { reject.mutate(item.match.id); }}
                  >
                    Reject
                  </button>
                </div>
              </li>
            ))}
            {(queue.data ?? []).length === 0 ? (
              <li className="text-sm text-ink-300">The queue is empty.</li>
            ) : null}
          </ul>
        )}
      </section>

      <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Comparison table">
        <div className="flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
          <div>
            <h2 className="text-sm font-semibold text-ink-100">Products</h2>
            <p className="mt-1 text-xs text-ink-400">Select a product row to open its price history and source pages.</p>
          </div>
          <label className="flex items-center gap-2 text-xs text-ink-300">
            Currency
            <select
              className={inputClass}
              value={currency}
              onChange={(event) => { setCurrency(event.target.value); }}
              aria-label="Currency filter"
            >
              {currencyOptions.map((code) => (
                <option key={code} value={code}>{code}</option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className={buttonClass}
            onClick={exportSummary}
            disabled={rows.length === 0}
            title="Download the comparison table as CSV"
          >
            Export CSV
          </button>
        </div>
        {summary.isLoading ? (
          <SkeletonCards count={2} />
        ) : (
        <div className="mt-3 overflow-x-auto">
          <table className="w-full min-w-[640px] text-left text-xs text-ink-200">
            <caption className="sr-only">Product price comparison</caption>
            <thead>
              <tr className="text-ink-300">
                <th scope="col" className="py-2">Product</th>
                <th scope="col" className="py-2">Your price</th>
                <th scope="col" className="py-2">Competitor range</th>
                <th scope="col" className="py-2">vs median</th>
                <th scope="col" className="py-2">Samples</th>
                <th scope="col" className="py-2">Last observed</th>
                <th scope="col" className="py-2">Match</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row: SummaryRow) => (
                <tr key={row.product_id} className="border-t border-navy-700">
                  <td className="py-2">
                    <button
                      type="button"
                      className="text-left text-ink-100 hover:underline"
                      onClick={() => { setSelectedId(row.product_id); }}
                    >
                      {row.product_name}
                    </button>
                  </td>
                  <td className="py-2">
                    {moneyText(row.position.customer_price, row.position.currency)}
                  </td>
                  <td className="py-2">
                    {row.buckets.length === 0
                      ? "no comparable set yet"
                      : row.buckets
                          .map(
                            (bucket) =>
                              `${bucket.currency} ${Number(bucket.minimum).toFixed(2)}–${Number(bucket.maximum).toFixed(2)}`,
                          )
                          .join(" · ")}
                  </td>
                  <td className="py-2">
                    {row.position.comparable ? (
                      <>
                        <span className="whitespace-nowrap">
                          {moneyText(row.position.absolute_to_median, row.position.currency)} ({percentText(row.position.percent_to_median)})
                        </span>
                        <span className="ml-2 inline-flex align-middle">
                          <DeltaBadge
                            value={row.position.percent_to_median === null ? null : Number(row.position.percent_to_median)}
                            goodWhen="down"
                          />
                        </span>
                      </>
                    ) : (
                      "not comparable"
                    )}
                  </td>
                  <td className="py-2">
                    {row.buckets.reduce((total, bucket) => total + bucket.sample_count, 0)}
                  </td>
                  <td className="py-2">
                    {row.buckets
                      .map((bucket) => formatDate(bucket.last_observed_at))
                      .join(" · ") || "—"}
                  </td>
                  <td className="py-2">{row.match_confidence ?? "none"}</td>
                </tr>
              ))}
              {rows.length === 0 ? (
                <tr>
                  <td className="py-3 text-ink-300" colSpan={7}>
                    No observed products yet — import your catalogue or collect a competitor site.
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
        )}
      </section>

      {selectedId !== null ? (
        <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Price history">
          <h2 className="text-sm font-semibold text-ink-100">
            Price history — {rows.find((row) => row.product_id === selectedId)?.product_name ?? "selected product"} ({currency})
          </h2>
          {history.isLoading || comparable.isLoading ? (
            <p className="mt-3 text-sm text-ink-300">Loading…</p>
          ) : (
            <>
              {comparable.data ? (
                <p className="mt-1 text-xs text-ink-300">
                  {comparable.data.competitor_points} competitor point(s) ·{" "}
                  {comparable.data.customer_points} of yours ·{" "}
                  {comparable.data.position.comparable
                    ? "comparable"
                    : comparable.data.position.not_comparable_reason}
                </p>
              ) : null}
              {history.data ? <HistoryChart history={history.data} /> : null}
              {history.data ? (
                <div className="mt-4 rounded-xl border border-navy-700 bg-navy-900/50 p-3">
                  <h3 className="text-xs font-semibold text-ink-100">Observed source pages</h3>
                  <ul className="mt-2 flex flex-wrap gap-2">
                    {uniqueSourceRows(history.data).map((source) => (
                      <li key={source.id} className="flex items-center gap-2 rounded-lg border border-navy-700 px-2.5 py-2 text-xs">
                        <span className="text-ink-200">{source.name}</span>
                        {source.url ? <SourceLink href={source.url}>open exact listing</SourceLink> : <span className="text-ink-500">URL not recorded</span>}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
              <h3 className="mt-4 text-xs font-semibold text-ink-200">Detected changes</h3>
              {history.data && history.data.changes.length > 0 ? (
                <div className="mt-2 overflow-x-auto">
                  <table className="w-full min-w-[560px] text-left text-xs text-ink-200">
                    <caption className="sr-only">Detected price changes</caption>
                    <thead>
                      <tr className="text-ink-300">
                        <th scope="col" className="py-2">Before</th>
                        <th scope="col" className="py-2">After</th>
                        <th scope="col" className="py-2">Δ</th>
                        <th scope="col" className="py-2">Detected</th>
                        <th scope="col" className="py-2">Confidence</th>
                        <th scope="col" className="py-2">Source</th>
                      </tr>
                    </thead>
                    <tbody>
                      {history.data.changes.map((change, index) => (
                        <tr
                          key={`${change.after_observation_id}-${String(index)}`}
                          className="border-t border-navy-700"
                        >
                          <td className="py-2">{formatMoney(Number(change.before), change.currency)}</td>
                          <td className="py-2">{formatMoney(Number(change.after), change.currency)}</td>
                          <td className="py-2">
                            {Number(change.absolute_delta).toFixed(2)} (
                            {percentText(change.percent_delta)})
                          </td>
                          <td className="py-2">{formatDate(change.detected_at)}</td>
                          <td className="py-2">{change.confidence}</td>
                          <td className="py-2">{change.source_url ? <SourceLink href={change.source_url}>open listing</SourceLink> : <span className="text-ink-500">not recorded</span>}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="mt-2 text-xs text-ink-300">No price changes detected in this bucket.</p>
              )}
            </>
          )}
        </section>
      ) : null}
    </div>
  );
}

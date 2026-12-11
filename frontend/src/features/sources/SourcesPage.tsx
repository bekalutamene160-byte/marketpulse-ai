/**
 * Sources page (Phase 6): the public-website connection lifecycle.
 *
 * The flow mirrors the backend's honesty contract (blueprint 8.2):
 *  1. Register a URL — the source starts `pending`; nothing has been fetched yet.
 *  2. Inspect — a bounded discovery produces the CAPABILITY REPORT: per
 *     ability `verified`/`not_verified`/`unsupported`/`unknown`, sample
 *     records, robots status. Loading a homepage proves nothing, so the page
 *     shows exactly what was actually seen.
 *  3. Approve — the gate: pick the category the collection validates against,
 *     optionally a sync cadence. Sync-now is always available for approved
 *     sources (Idempotency-Key required — a double click cannot double-run).
 *  4. Health is visible: last attempt vs last success, the failure streak, and
 *     the next scheduled run — stale/failed is never displayed as current.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button, TextField } from "../../components/ui/Controls";
import { SourceLink } from "../../components/research";
import { AISummaryCard } from "../../components/AISummaryCard";
import { StatCard } from "../../components/ui/Wow";
import { explainInline } from "../../lib/explain";
import { formatDateTime } from "../../lib/format";
import {
  Card,
  EmptyState,
  ErrorState,
  PageHeader,
  StatusBadge,
} from "../../components/ui/Feedback";
import {
  apiSourcesApi,
  catalogueApi,
  webSourcesApi,
  type ApiConnectResult,
  type CapabilityReport,
  type WebSourceDetail,
  type WebhookReceiptRow,
} from "../../lib/api";

function messageOf(error: unknown): string {
  // v7: every error carries a plain-language hint (what to do next), not just a code.
  return explainInline(error);
}

/** v7: one-click copy for the values a store admin needs pasted exactly. */
function CopyButton({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="rounded border border-white/10 bg-navy-800 px-2 py-0.5 text-[11px] text-ink-200 hover:bg-navy-700"
      onClick={() => {
        void navigator.clipboard.writeText(value).then(() => {
          setCopied(true);
          window.setTimeout(() => {
            setCopied(false);
          }, 1500);
        });
      }}
    >
      {copied ? "Copied!" : label}
    </button>
  );
}

const STATUS_TONES: Record<string, "ok" | "warn" | "error" | "info"> = {
  approved: "ok",
  inspected: "info",
  pending: "warn",
  paused: "warn",
  blocked: "error",
};

const CAP_TONES: Record<string, "ok" | "warn" | "error" | "info"> = {
  verified: "ok",
  not_verified: "warn",
  unsupported: "error",
  unknown: "info",
};

function freshness(detail: WebSourceDetail): { label: string; tone: "ok" | "warn" | "error" | "info" } {
  if (detail.last_sync_error_code !== null && detail.last_sync_ok_at === null) {
    return { label: `failed (${detail.last_sync_error_code})`, tone: "error" };
  }
  if (detail.sync_failure_streak > 0) {
    return { label: `failing (${String(detail.sync_failure_streak)}x)`, tone: "error" };
  }
  if (detail.last_sync_ok_at !== null) return { label: "collected", tone: "ok" };
  if (detail.last_sync_at !== null) return { label: "attempted, not yet successful", tone: "warn" };
  return { label: "never collected", tone: "info" };
}

export function SourcesPage() {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [categorySlug, setCategorySlug] = useState("");
  const [cadenceHours, setCadenceHours] = useState("24");
  const [scheduleOverride, setScheduleOverride] = useState<string | null>(null);
  const [report, setReport] = useState<CapabilityReport | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  // v9.7.3: "Try again" must actually retry. The mutation that failed stores
  // its own retry closure here, so the button re-runs the real action instead
  // of only clearing the message (the old button lied about retrying).
  const [actionRetry, setActionRetry] = useState<(() => void) | null>(null);
  const [apiName, setApiName] = useState("");
  const [apiBaseUrl, setApiBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [apiCreated, setApiCreated] = useState<ApiConnectResult | null>(null);
  const [apiReport, setApiReport] = useState<Record<string, unknown> | null>(null);

  const reportActionError = (error: unknown, retry?: () => void) => {
    setActionError(messageOf(error));
    setActionRetry(retry ?? null);
  };
  const clearActionError = () => {
    setActionError(null);
    setActionRetry(null);
  };
  /** Selecting a different source clears its approve-form draft, so one
   * card's category choice can never leak into another card's controls. */
  const selectSource = (sourceId: string | null) => {
    setSelectedId(sourceId);
    setScheduleOverride(null);
    setCategorySlug("");
    setCadenceHours("24");
  };

  const sources = useQuery({ queryKey: ["sources"], queryFn: () => catalogueApi.sources() });
  const categories = useQuery({ queryKey: ["categories"], queryFn: () => catalogueApi.categories() });
  const detail = useQuery({
    queryKey: ["web-source", selectedId],
    queryFn: () => webSourcesApi.detail(selectedId ?? ""),
    enabled: selectedId !== null,
  });
  const selectedListSource = (sources.data ?? []).find((source) => source.id === selectedId) ?? null;
  const isSelectedApi = selectedListSource?.source_type === "api";
  const apiDetail = useQuery({
    queryKey: ["api-source", selectedId],
    queryFn: () => apiSourcesApi.detail(selectedId ?? ""),
    enabled: selectedId !== null && isSelectedApi,
  });
  const receipts = useQuery({
    queryKey: ["api-source-receipts", selectedId],
    queryFn: () => apiSourcesApi.receipts(selectedId ?? ""),
    enabled: selectedId !== null && isSelectedApi,
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["sources"] });
    if (selectedId !== null) void queryClient.invalidateQueries({ queryKey: ["web-source", selectedId] });
  };

  const register = useMutation({
    mutationFn: () => webSourcesApi.register({ name, source_url: url }),
    onSuccess: (created) => {
      setName("");
      setUrl("");
      selectSource(created.id);
      clearActionError();
      invalidate();
    },
    onError: (error) => { reportActionError(error, () => { register.mutate(); }); },
  });

  const inspect = useMutation({
    mutationFn: (sourceId: string) => webSourcesApi.inspect(sourceId),
    onSuccess: (capabilityReport) => {
      setReport(capabilityReport);
      clearActionError();
      invalidate();
    },
    onError: (error, sourceId) => {
      setReport(null);
      reportActionError(error, () => { inspect.mutate(sourceId); });
    },
  });

  const approve = useMutation({
    mutationFn: (sourceId: string) =>
      webSourcesApi.approve(sourceId, {
        category_slug: categorySlug,
        cadence_seconds: cadenceHours === "" ? null : Number(cadenceHours) * 3600,
      }),
    onSuccess: () => {
      setActionError(null);
      setActionRetry(null);
      invalidate();
    },
    onError: (error) => { reportActionError(error); },
  });

  const pause = useMutation({
    mutationFn: (sourceId: string) => webSourcesApi.pause(sourceId),
    onSuccess: () => {
      setActionError(null);
      setActionRetry(null);
      invalidate();
    },
    onError: (error) => { reportActionError(error); },
  });

  const resume = useMutation({
    mutationFn: (sourceId: string) => webSourcesApi.resume(sourceId),
    onSuccess: () => {
      setActionError(null);
      setActionRetry(null);
      invalidate();
    },
    onError: (error) => { reportActionError(error); },
  });

  const sync = useMutation({
    mutationFn: (sourceId: string) =>
      webSourcesApi.sync(sourceId, crypto.randomUUID()),
    onSuccess: () => {
      clearActionError();
      invalidate();
    },
    onError: (error, sourceId) => { reportActionError(error, () => { sync.mutate(sourceId); }); },
  });

  const setSchedule = useMutation({
    mutationFn: (input: { sourceId: string; cadenceSeconds: number | null }) =>
      webSourcesApi.setSchedule(input.sourceId, input.cadenceSeconds),
    onSuccess: () => {
      setScheduleOverride(null);
      setActionError(null);
      setActionRetry(null);
      invalidate();
    },
    onError: (error) => { reportActionError(error); },
  });

  const apiConnect = useMutation({
    mutationFn: () =>
      apiSourcesApi.connect({
        name: apiName.trim(),
        base_url: apiBaseUrl.trim(),
        consumer_key: apiKey.trim(),
        consumer_secret: apiSecret,
      }),
    onSuccess: (created) => {
      setApiName("");
      setApiBaseUrl("");
      setApiKey("");
      setApiSecret("");
      setApiCreated(created);
      setApiReport(null);
      selectSource(created.source.id);
      clearActionError();
      invalidate();
    },
    onError: (error) => { reportActionError(error, () => { apiConnect.mutate(); }); },
  });

  const apiInspect = useMutation({
    mutationFn: (sourceId: string) => apiSourcesApi.inspect(sourceId),
    onSuccess: (inspection) => {
      setApiReport(inspection);
      clearActionError();
    },
    onError: (error, sourceId) => {
      setApiReport(null);
      reportActionError(error, () => { apiInspect.mutate(sourceId); });
    },
  });

  const apiApprove = useMutation({
    mutationFn: (sourceId: string) => apiSourcesApi.approve(sourceId, categorySlug),
    onSuccess: (approved) => {
      setApiCreated(null);
      setApiReport(null);
      selectSource(approved.id);
      setScheduleOverride(null);
      setActionError(null);
      setActionRetry(null);
      invalidate();
    },
    onError: (error) => { reportActionError(error); },
  });

  const apiSync = useMutation({
    mutationFn: (sourceId: string) => apiSourcesApi.sync(sourceId, crypto.randomUUID()),
    onSuccess: () => {
      setActionError(null);
      setActionRetry(null);
      invalidate();
    },
    onError: (error) => { reportActionError(error); },
  });

  const webSources = (sources.data ?? []).filter((source) => source.source_type === "web");
  const apiSources = (sources.data ?? []).filter((source) => source.source_type === "api");
  const selected = detail.data ?? null;

  // The cadence select follows the stored schedule until the user overrides it
  // for this session; saving (or switching sources) clears the override so the
  // stored value shows again — no effect needed, plain derivation.
  const storedHours =
    selected === null || selected.sync_cadence_seconds === null
      ? ""
      : String(Math.round(selected.sync_cadence_seconds / 3600));
  const scheduleValue = scheduleOverride ?? storedHours;

  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-6 p-4">
      <PageHeader
        title="Sources"
        subtitle="Connect public catalogue websites or WooCommerce-shaped API stores: inspect what they expose, approve what to monitor, and watch collection health."
      />
      <AISummaryCard page="sources" title="Sources" payload={sources.data ?? null} />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Registered sources" value={(sources.data ?? []).length} tone="gold" sub="websites + API stores you own" />
        <StatCard label="Web sources" value={webSources.length} tone="info" sub="public catalogue pages inspected" />
        <StatCard label="API sources" value={apiSources.length} tone="ok" sub="WooCommerce-shaped endpoints" />
        <StatCard label="Customer-owned" value={(sources.data ?? []).filter((source) => source.is_customer_owned).length} tone="warn" sub="registered as your own storefront" />
      </div>

      <Card className="p-4">
        <h2 className="mb-3 text-sm font-semibold text-ink-100">Register a website</h2>
        <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
          <TextField
            id="web-source-name"
            label="Name"
            value={name}
            onChange={(event) => { setName(event.target.value); }}
            placeholder="e.g. Acme Electronics"
          />
          <TextField
            id="web-source-url"
            label="Catalogue URL (https)"
            value={url}
            onChange={(event) => { setUrl(event.target.value); }}
            placeholder="https://example.com/catalogue"
          />
          <Button
            onClick={() => { register.mutate(); }}
            disabled={register.isPending || name.trim() === "" || url.trim() === ""}
          >
            {register.isPending ? "Registering…" : "Register"}
          </Button>
        </div>
        <p className="mt-2 text-xs text-ink-400">
          Registration checks the URL shape only; the safety inspection runs when you inspect.
        </p>
      </Card>

      <Card className="p-4">
        <h2 className="mb-3 text-sm font-semibold text-ink-100">
          Connect an API store (WooCommerce-shaped)
        </h2>
        <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
          <TextField
            id="api-store-name"
            label="Store name"
            value={apiName}
            onChange={(event) => { setApiName(event.target.value); }}
            placeholder="e.g. Acme storefront"
          />
          <TextField
            id="api-store-url"
            label="Store base URL"
            value={apiBaseUrl}
            onChange={(event) => { setApiBaseUrl(event.target.value); }}
            placeholder="https://store.acme.com"
          />
          <TextField
            id="api-store-key"
            label="Consumer key"
            value={apiKey}
            onChange={(event) => { setApiKey(event.target.value); }}
            placeholder="ck_…"
          />
          <TextField
            id="api-store-secret"
            label="Consumer secret"
            value={apiSecret}
            onChange={(event) => { setApiSecret(event.target.value); }}
            placeholder="cs_…"
          />
          <Button
            onClick={() => { apiConnect.mutate(); }}
            disabled={
              apiConnect.isPending ||
              apiName.trim() === "" ||
              apiBaseUrl.trim() === "" ||
              apiKey.trim() === "" ||
              apiSecret === ""
            }
          >
            {apiConnect.isPending ? "Connecting…" : "Connect"}
          </Button>
        </div>
        <p className="mt-2 text-xs text-ink-400">
          Credentials are stored encrypted (FR-014); the webhook secret is shown once after
          connecting, and the inspection shows whether the store labels its demo data.
        </p>
      </Card>

      {actionError !== null && (
        <ErrorState
          message={actionError}
          {...(actionRetry === null
            ? { onRetry: () => { clearActionError(); } }
            : { onRetry: actionRetry })}
        />
      )}

      {apiCreated !== null && (
        <Card className="p-4">
          <h2 className="text-sm font-semibold text-ink-100">
            {apiCreated.source.name} connected — webhook setup
          </h2>
          <p className="mt-2 text-xs text-ink-300">
            Delivery URL — paste this into the store&apos;s webhook admin (it is a full http URL, exactly
            what the admin&apos;s validation requires):
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <p className="break-all font-mono text-xs text-gold-300">{apiCreated.webhook_url}</p>
            <CopyButton value={apiCreated.webhook_url} label="Copy URL" />
          </div>
          <p className="mt-2 text-xs text-amber-200">
            Webhook secret — shown ONCE (FR-014). Copy it into the store admin now:
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <p className="break-all font-mono text-xs text-amber-200">{apiCreated.webhook_secret}</p>
            <CopyButton value={apiCreated.webhook_secret} label="Copy secret" />
          </div>
          <p className="mt-2 text-xs text-ink-400">
            Consumer key hint: {apiCreated.consumer_key_hint}
          </p>
          <div className="mt-3 flex flex-wrap items-end gap-2">
            <Button
              onClick={() => { apiInspect.mutate(apiCreated.source.id); }}
              disabled={apiInspect.isPending}
            >
              {apiInspect.isPending ? "Inspecting…" : "Inspect store"}
            </Button>
            <select
              aria-label="Category for API collection"
              className="rounded border border-white/10 bg-navy-800 px-2 py-1.5 text-sm text-ink-100"
              value={categorySlug}
              onChange={(event) => { setCategorySlug(event.target.value); }}
            >
              <option value="">Category…</option>
              {(categories.data ?? []).map((category) => (
                <option key={category.id} value={category.slug}>
                  {category.display_name}
                </option>
              ))}
            </select>
            <Button
              onClick={() => { apiApprove.mutate(apiCreated.source.id); }}
              disabled={apiApprove.isPending || categorySlug === ""}
            >
              {apiApprove.isPending ? "Approving…" : "Approve"}
            </Button>
          </div>
          {apiReport !== null && <ApiReportView report={apiReport} />}
        </Card>
      )}

      {sources.isLoading && <p className="text-sm text-ink-300">Loading sources…</p>}
      {sources.isError && <ErrorState message={messageOf(sources.error)} />}

      {!sources.isLoading && webSources.length === 0 && (
        <EmptyState
          title="No website sources yet"
          hint="Register a public catalogue URL above to begin the inspection → approval flow."
        />
      )}

      <div className="flex flex-col gap-3">
        {webSources.map((source) => (
          <Card key={source.id} className="flex flex-col gap-2 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <button
                type="button"
                className="text-left text-sm font-semibold text-ink-100 hover:underline"
                onClick={() => { selectSource(source.id); }}
              >
                {source.name}
              </button>
              {selected !== null && selected.id === source.id ? (
                <StatusBadge
                  tone={STATUS_TONES[selected.status] ?? "info"}
                  label={selected.status}
                />
              ) : (
                <span className="text-xs text-ink-400">Select to view status</span>
              )}
            </div>
            {selected !== null && selected.id === source.id && (
              <div className="flex flex-col gap-3">
                <div className="flex flex-wrap items-center gap-2 text-xs text-ink-300">
                  <span className="break-all">{selected.source_url}</span>
                  <SourceLink href={selected.source_url}>open registered source</SourceLink>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button onClick={() => { inspect.mutate(selected.id); }} disabled={inspect.isPending}>
                    {inspect.isPending ? "Inspecting…" : "Inspect"}
                  </Button>
                  {selected.status !== "approved" && (
                    <span className="flex items-end gap-2">
                      <select
                        aria-label="Category for collection"
                        className="rounded border border-white/10 bg-navy-800 px-2 py-1.5 text-sm text-ink-100"
                        value={categorySlug}
                        onChange={(event) => { setCategorySlug(event.target.value); }}
                      >
                        <option value="">Category…</option>
                        {(categories.data ?? []).map((category) => (
                          <option key={category.id} value={category.slug}>
                            {category.display_name}
                          </option>
                        ))}
                      </select>
                      <select
                        aria-label="Sync cadence"
                        className="rounded border border-white/10 bg-navy-800 px-2 py-1.5 text-sm text-ink-100"
                        value={cadenceHours}
                        onChange={(event) => { setCadenceHours(event.target.value); }}
                      >
                        <option value="24">Daily</option>
                        <option value="168">Weekly</option>
                        <option value="">Manual only</option>
                      </select>
                      <Button
                        onClick={() => { approve.mutate(selected.id); }}
                        disabled={approve.isPending || categorySlug === ""}
                      >
                        {approve.isPending ? "Approving…" : "Approve"}
                      </Button>
                    </span>
                  )}
                  {selected.status === "approved" && (
                    <>
                      <Button onClick={() => { sync.mutate(selected.id); }} disabled={sync.isPending}>
                        {sync.isPending ? "Syncing…" : "Sync now"}
                      </Button>
                      <Button onClick={() => { pause.mutate(selected.id); }} disabled={pause.isPending}>
                        Pause
                      </Button>
                    </>
                  )}
                  {selected.status === "paused" && (
                    <Button onClick={() => { resume.mutate(selected.id); }} disabled={resume.isPending}>
                      Resume
                    </Button>
                  )}
                </div>
                {selected.status === "approved" && (
                  <div className="flex flex-wrap items-center gap-2 text-xs text-ink-300">
                    <span>Collection schedule</span>
                    <select
                      aria-label="Update collection cadence"
                      className="rounded border border-white/10 bg-navy-800 px-2 py-1.5 text-sm text-ink-100"
                      value={scheduleValue}
                      onChange={(event) => { setScheduleOverride(event.target.value); }}
                    >
                      <option value="24">Daily (24h)</option>
                      <option value="168">Weekly (168h)</option>
                      <option value="">Manual only</option>
                    </select>
                    <Button
                      onClick={() => {
                        setSchedule.mutate({
                          sourceId: selected.id,
                          cadenceSeconds: scheduleValue === "" ? null : Number(scheduleValue) * 3600,
                        });
                      }}
                      disabled={setSchedule.isPending}
                    >
                      {setSchedule.isPending ? "Saving…" : "Save schedule"}
                    </Button>
                    <span className="text-ink-400">
                      current:{" "}
                      {selected.sync_cadence_seconds === null
                        ? "manual only"
                        : `${String(Math.round(selected.sync_cadence_seconds / 3600))}h`}
                    </span>
                  </div>
                )}
                {selected.status === "approved" && (
                  <div className="text-xs text-ink-300">
                    <span>Health: </span>
                    <StatusBadge {...freshness(selected)} />
                    {selected.next_sync_at !== null && (
                      <span className="ml-2">next sync scheduled</span>
                    )}
                  </div>
                )}
                {report !== null && selected.id === source.id && (
                  <CapabilityReportView report={report} />
                )}
              </div>
            )}
          </Card>
        ))}
      </div>

      {apiSources.length > 0 && (
        <h2 className="text-sm font-semibold text-ink-100">API stores</h2>
      )}
      <div className="flex flex-col gap-3">
        {apiSources.map((source) => (
          <Card key={source.id} className="flex flex-col gap-2 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <button
                type="button"
                className="text-left text-sm font-semibold text-ink-100 hover:underline"
                onClick={() => { selectSource(source.id); }}
              >
                {source.name}
              </button>
              {selected !== null && selected.id === source.id ? (
                <StatusBadge
                  tone={STATUS_TONES[selected.status] ?? "info"}
                  label={selected.status}
                />
              ) : (
                <span className="text-xs text-ink-400">Select to view status</span>
              )}
            </div>
            {selected !== null && selected.id === source.id && (
              <div className="flex flex-col gap-2">
                <div className="flex flex-wrap items-center gap-2 text-xs text-ink-300">
                  <span className="break-all">{selected.source_url}</span>
                  <SourceLink href={selected.source_url}>open registered source</SourceLink>
                </div>
                {apiDetail.data !== undefined && (
                  <div className="rounded border border-white/10 p-3 text-xs text-ink-300">
                    <p>
                      Demo data:{" "}
                      {apiDetail.data.is_demo_data ? (
                        <span className="text-gold-300">LABELLED (synthetic)</span>
                      ) : (
                        <span className="text-amber-200">not labelled</span>
                      )}
                    </p>
                    <div className="flex flex-wrap items-center gap-2">
                      <p className="break-all">
                        Webhook:{" "}
                        <span className="font-mono text-gold-300">{apiDetail.data.webhook_url}</span>
                      </p>
                      <CopyButton value={apiDetail.data.webhook_url} label="Copy URL" />
                    </div>
                    <p>
                      Key hint: {apiDetail.data.consumer_key_hint ?? "—"} · credentials stored:{" "}
                      {apiDetail.data.credentials_stored ? "yes" : "no"}
                    </p>
                  </div>
                )}
                <div className="flex flex-wrap items-end gap-2">
                  {selected.status !== "approved" && (
                    <span className="flex items-end gap-2">
                      <select
                        aria-label="Category for API collection"
                        className="rounded border border-white/10 bg-navy-800 px-2 py-1.5 text-sm text-ink-100"
                        value={categorySlug}
                        onChange={(event) => { setCategorySlug(event.target.value); }}
                      >
                        <option value="">Category…</option>
                        {(categories.data ?? []).map((category) => (
                          <option key={category.id} value={category.slug}>
                            {category.display_name}
                          </option>
                        ))}
                      </select>
                      <Button
                        onClick={() => { apiApprove.mutate(selected.id); }}
                        disabled={apiApprove.isPending || categorySlug === ""}
                      >
                        {apiApprove.isPending ? "Approving…" : "Approve"}
                      </Button>
                    </span>
                  )}
                  {selected.status === "approved" && (
                    <Button onClick={() => { apiSync.mutate(selected.id); }} disabled={apiSync.isPending}>
                      {apiSync.isPending ? "Syncing…" : "Sync catalogue"}
                    </Button>
                  )}
                </div>
                {(receipts.data ?? []).length > 0 && (
                  <div className="rounded border border-white/10 p-3">
                    <p className="text-xs font-semibold text-ink-300">Webhook deliveries</p>
                    <ul className="mt-1 flex flex-col gap-0.5">
                      {(receipts.data ?? []).slice(0, 5).map((receipt: WebhookReceiptRow) => (
                        <li key={receipt.id} className="flex items-center gap-2 text-xs text-ink-200">
                          <StatusBadge
                            tone={receipt.signature_valid ? "ok" : "error"}
                            label={receipt.status}
                          />
                          <span>
                            {receipt.topic} · {formatDateTime(receipt.received_at)}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </Card>
        ))}
      </div>
    </div>
  );
}

export function CapabilityReportView({ report }: { report: CapabilityReport }) {
  return (
    <div className="rounded border border-white/10 p-3">
      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-300">
        Capability report (extractor {report.extractor_version}, {report.pages_fetched} page(s))
      </h3>
      {report.error !== undefined && (
        <p className="mb-2 text-xs text-status-error">
          Inspection stopped: {report.message ?? report.error}
        </p>
      )}
      <ul className="flex flex-col gap-1">
        {Object.entries(report.capabilities).map(([capability, [state, detail]]) => (
          <li key={capability} className="flex items-center gap-2 text-xs text-ink-200">
            <StatusBadge tone={CAP_TONES[state] ?? "info"} label={state} />
            <span className="font-medium">{capability.replace(/_/g, " ")}</span>
            <span className="text-ink-400">— {detail}</span>
          </li>
        ))}
      </ul>
      <p className="mt-2 text-xs text-ink-400">
        robots.txt: {report.robots.unreachable ? "unreachable (no restrictions; not authorization)" : `${String(report.robots.rules)} rule(s)`}
      </p>
      {report.samples.length > 0 && (
        <div className="mt-2">
          <p className="text-xs font-semibold text-ink-300">Sample records</p>
          <ul className="mt-1 flex flex-col gap-0.5">
            {report.samples.map((sample, index) => (
              <li key={index} className="text-xs text-ink-200">
                {sample.title ?? "(untitled)"} — {sample.price_text ?? "no price"}
                {sample.currency !== null ? ` ${sample.currency}` : ""}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

export function ApiReportView({ report }: { report: Record<string, unknown> }) {
  const capabilities = (report["capabilities"] ?? {}) as Record<string, [string, string]>;
  const demo = report["is_demo_data"] === true;
  const note = report["note"];
  const connectorValue = report["connector"];
  const connector = typeof connectorValue === "string" ? connectorValue : "woocommerce";
  return (
    <div className="mt-3 rounded border border-white/10 p-3">
      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-300">
        API inspection report ({connector})
      </h3>
      <ul className="flex flex-col gap-1">
        <li className="flex items-center gap-2 text-xs text-ink-200">
          <StatusBadge tone={demo ? "ok" : "warn"} label={demo ? "demo data labelled" : "demo data NOT labelled"} />
          <span className="text-ink-400">
            {demo
              ? "every probed product carries is_demo_data=true — synthetic data, safely isolated"
              : "the store did NOT label its data as demo; treat it as customer-owned"}
          </span>
        </li>
        {Object.entries(capabilities).map(([capability, [state, detail]]) => (
          <li key={capability} className="flex items-center gap-2 text-xs text-ink-200">
            <StatusBadge tone={CAP_TONES[state] ?? "info"} label={state} />
            <span className="font-medium">{capability.replace(/_/g, " ")}</span>
            <span className="text-ink-400">— {detail}</span>
          </li>
        ))}
      </ul>
      {typeof note === "string" && note !== "" ? (
        <p className="mt-2 text-xs text-ink-400">{note}</p>
      ) : null}
    </div>
  );
}

/**
 * Notifications page (Phase 9, blueprint §12.5): the in-app notification
 * center with unread count, severity filters, read/acknowledge/resolve, and
 * expandable §12.3 evidence (before/after, source, why-fired, a next action
 * LABELLED a suggestion). The FR-082 panels (rules tuning + preferences) live
 * here too. Restraint is the design rule: quiet severity colors, honest
 * delivery outcomes, no fabricated freshness.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useState } from "react";
import { PageIntro, SourceLink } from "../../components/research";
import { AISummaryCard } from "../../components/AISummaryCard";
import { pushToast, SkeletonCards } from "../../components/ui/Advanced";
import { StatCard } from "../../components/ui/Wow";

import {
  notificationsApi,
  type AlertRow,
  type AlertRuleRow,
} from "../../lib/api";
import { formatDateTime, messageOf } from "../../lib/format";

const SEVERITY_CLASS: Record<string, string> = {
  info: "bg-navy-800 text-ink-200",
  low: "bg-navy-800 text-ink-100",
  medium: "bg-amber-900/40 text-amber-200",
  high: "bg-rose-900/40 text-rose-200",
  critical: "bg-rose-800/60 text-rose-100",
};

const RULE_TYPE_LABELS: Record<string, string> = {
  price_change: "Price changes",
  source_health: "Source health",
  new_competitor_listing: "New listings",
  match_needs_review: "Match reviews",
};

function evidenceLines(alert: AlertRow): Array<[string, string]> {
  const lines: Array<[string, string]> = [];
  for (const key of [
    "before",
    "after",
    "currency",
    "source_name",
    "confidence",
    "freshness",
    "why_fired",
    "error_code",
  ]) {
    const value = alert.evidence[key];
    if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
      lines.push([key.replace(/_/g, " "), String(value)]);
    }
  }
  return lines;
}

function EvidenceDetail({ alert }: { alert: AlertRow }) {
  return (
    <div className="mt-3 rounded-md border border-navy-700 bg-navy-900/60 p-3">
      <dl className="grid grid-cols-1 gap-1 text-xs text-ink-200 md:grid-cols-2">
        {evidenceLines(alert).map(([label, value]) => (
          <Fragment key={label}>
            <dt className="text-ink-300">{label}</dt>
            <dd>{value}</dd>
          </Fragment>
        ))}
        {typeof alert.evidence["before"] === "string" &&
        typeof alert.evidence["after"] === "string" ? (
          <>
            <dt className="text-ink-300">change</dt>
            <dd>
              {alert.evidence["before"]} → {alert.evidence["after"]}
              {typeof alert.evidence["currency"] === "string"
                ? ` ${alert.evidence["currency"]}`
                : ""}
            </dd>
          </>
        ) : null}
      </dl>
      {typeof alert.evidence["source_url"] === "string" ? (
        <div className="mt-3"><SourceLink href={alert.evidence["source_url"]}>open exact source page</SourceLink></div>
      ) : null}
      {typeof alert.evidence["suggestion"] === "string" ? (
        <p className="mt-2 text-xs italic text-ink-300">{alert.evidence["suggestion"]}</p>
      ) : null}
    </div>
  );
}

function NotificationCard({
  alert,
  onRead,
  onAcknowledge,
  onResolve,
  busy,
}: {
  alert: AlertRow;
  onRead: () => void;
  onAcknowledge: () => void;
  onResolve: () => void;
  busy: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const unread = alert.status === "unread";
  return (
    <li
      className={`rounded-md border p-3 ${
        unread ? "border-navy-600 bg-navy-800/40" : "border-navy-700 bg-navy-900/40"
      }`}
    >
      <div className="flex flex-col gap-2 md:flex-row md:items-start md:justify-between">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={`rounded px-2 py-0.5 text-[11px] uppercase tracking-wide ${
                SEVERITY_CLASS[alert.severity] ?? "bg-navy-800 text-ink-200"
              }`}
            >
              {alert.severity}
            </span>
            <span className="text-[11px] text-ink-300">
              {RULE_TYPE_LABELS[alert.rule_type] ?? alert.rule_type} ·{" "}
              {formatDateTime(alert.created_at)}
            </span>
            {unread ? <span className="text-[11px] text-ink-100">● unread</span> : null}
          </div>
          <button
            type="button"
            className="mt-1 text-left text-sm text-ink-100 hover:underline"
            onClick={() => { setExpanded((value) => !value); }}
          >
            {alert.title}
          </button>
          <p className="mt-0.5 text-xs text-ink-300">{alert.summary}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {unread ? (
            <button type="button" className="rounded-md border border-navy-600 px-2 py-1 text-xs text-ink-200 hover:bg-navy-800 disabled:opacity-50" onClick={onRead} disabled={busy}>
              Mark read
            </button>
          ) : null}
          {alert.status !== "acknowledged" && alert.status !== "resolved" ? (
            <button type="button" className="rounded-md border border-navy-600 px-2 py-1 text-xs text-ink-200 hover:bg-navy-800 disabled:opacity-50" onClick={onAcknowledge} disabled={busy}>
              Acknowledge
            </button>
          ) : null}
          {alert.status !== "resolved" ? (
            <button type="button" className="rounded-md border border-navy-600 px-2 py-1 text-xs text-ink-200 hover:bg-navy-800 disabled:opacity-50" onClick={onResolve} disabled={busy}>
              Resolve
            </button>
          ) : (
            <span className="rounded-md px-2 py-1 text-xs text-ink-300">resolved</span>
          )}
        </div>
      </div>
      {expanded ? <EvidenceDetail alert={alert} /> : null}
    </li>
  );
}

export function NotificationsPage() {
  const queryClient = useQueryClient();
  const [statusFilter, setStatusFilter] = useState<string>("");
  // v10.3: severity lens over the loaded inbox (chips, not another server call).
  const [severityFilter, setSeverityFilter] = useState<string>("");
  const [markAllPending, setMarkAllPending] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  // v9.7.3: one draft PER rule. The old single shared `thresholdDraft` string
  // mirrored every price-change rule's input at once, so typing a threshold
  // for one rule silently changed what "Set threshold" saved for all of them.
  const [thresholdDrafts, setThresholdDrafts] = useState<Record<string, string>>({});

  const notifications = useQuery({
    queryKey: ["notifications", statusFilter],
    queryFn: () =>
      notificationsApi.list(statusFilter ? { status: statusFilter } : {}),
  });
  const unread = useQuery({
    queryKey: ["unread-count"],
    queryFn: () => notificationsApi.unreadCount(),
  });
  const rules = useQuery({ queryKey: ["alert-rules"], queryFn: () => notificationsApi.rules() });
  const prefs = useQuery({
    queryKey: ["notification-prefs"],
    queryFn: () => notificationsApi.preferences(),
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["notifications"] });
    void queryClient.invalidateQueries({ queryKey: ["unread-count"] });
  };

  const transition = useMutation({
    mutationFn: async ({
      alertId,
      action,
    }: {
      alertId: string;
      action: "read" | "acknowledge" | "resolve";
    }) => {
      if (action === "read") return notificationsApi.markRead(alertId);
      if (action === "acknowledge") return notificationsApi.acknowledge(alertId);
      return notificationsApi.resolve(alertId);
    },
    onSuccess: () => {
      setActionError(null);
      invalidate();
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const ruleUpdate = useMutation({
    mutationFn: (input: { ruleId: string; changes: Parameters<typeof notificationsApi.updateRule>[1] }) =>
      notificationsApi.updateRule(input.ruleId, input.changes),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["alert-rules"] });
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const prefsUpdate = useMutation({
    mutationFn: (changes: Parameters<typeof notificationsApi.updatePreferences>[0]) =>
      notificationsApi.updatePreferences(changes),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["notification-prefs"] });
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const selectClass = "rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-100";
  const buttonClass =
    "rounded-md border border-navy-600 px-3 py-1.5 text-sm text-ink-100 hover:bg-navy-800 disabled:opacity-50";

  const prefsData = prefs.data;
  const rulesData = rules.data ?? [];
  const alerts = notifications.data ?? [];
  const visibleAlerts = severityFilter === ""
    ? alerts
    : alerts.filter((alert) => alert.severity === severityFilter);
  const unreadCount = alerts.filter((alert) => alert.status === "unread").length;

  /** v10.3: one click clears the whole unread inbox (honest toast when done). */
  async function markAllRead() {
    const unreadIds = alerts.filter((alert) => alert.status === "unread").map((alert) => alert.id);
    if (unreadIds.length === 0) return;
    setMarkAllPending(true);
    try {
      await Promise.all(unreadIds.map((id) => notificationsApi.markRead(id)));
      setActionError(null);
      invalidate();
      pushToast({
        title: `Marked ${String(unreadIds.length)} notification${unreadIds.length === 1 ? "" : "s"} as read`,
        description: "Your inbox is clear. Alert rules keep running.",
        tone: "ok",
      });
    } catch (error) {
      setActionError(messageOf(error));
    } finally {
      setMarkAllPending(false);
    }
  }

  return (
    <div className="flex flex-col gap-6">
      <PageIntro
        title="Notifications"
        subtitle="A decision-focused inbox for market changes, source health, and review requests. Every alert should carry evidence; a failed collection is a source problem, never a market change."
        note={unread.data && unread.data.unread > 0 ? `${String(unread.data.unread)} unread notifications need attention.` : "You're up to date. New market and monitoring events will appear here."}
      />
      <AISummaryCard page="notifications" title="Notifications" payload={notifications.data ?? null} />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="In inbox" value={(notifications.data ?? []).length} tone="gold" sub="alerts this workspace has received" />
        <StatCard label="Unread" value={(notifications.data ?? []).filter((a) => !a.read_at).length} tone="warn" sub="waiting for you to open" />
        <StatCard label="Unresolved" value={(notifications.data ?? []).filter((a) => a.resolved_at === null).length} tone="info" sub="still open, acknowledged or not" />
        <StatCard label="High severity" value={(notifications.data ?? []).filter((a) => a.severity === "high").length} tone={(notifications.data ?? []).some((a) => a.severity === "high") ? "fail" : "ok"} sub="highest urgency class" />
      </div>

      {actionError !== null ? (
        <p role="alert" className="rounded-md border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">
          {actionError}
        </p>
      ) : null}

      <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Notification list">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-ink-100">Inbox</h2>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className={buttonClass}
              onClick={() => { void markAllRead(); }}
              disabled={unreadCount === 0 || markAllPending}
              title={unreadCount === 0 ? "Nothing unread" : `Mark ${String(unreadCount)} as read`}
            >
              {markAllPending ? "Marking…" : `Mark all read${unreadCount > 0 ? ` (${String(unreadCount)})` : ""}`}
            </button>
            <label className="flex items-center gap-2 text-xs text-ink-300">
              Status
              <select
                className={selectClass}
                value={statusFilter}
                onChange={(event) => { setStatusFilter(event.target.value); }}
                aria-label="Status filter"
              >
                <option value="">all</option>
                <option value="unread">unread</option>
                <option value="read">read</option>
                <option value="acknowledged">acknowledged</option>
                <option value="resolved">resolved</option>
              </select>
            </label>
          </div>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-1.5" role="group" aria-label="Severity filter">
          {["", "info", "low", "medium", "high", "critical"].map((severity) => (
            <button
              key={severity === "" ? "all" : severity}
              type="button"
              className={`mp-chip ${severityFilter === severity ? "mp-chip--gold" : ""}`}
              aria-pressed={severityFilter === severity}
              onClick={() => { setSeverityFilter(severity); }}
            >
              {severity === "" ? "all severities" : severity}
            </button>
          ))}
        </div>
        {notifications.isLoading ? (
          <SkeletonCards count={2} />
        ) : (
          <ul className="mt-3 flex flex-col gap-3">
            {visibleAlerts.map((alert: AlertRow) => (
              <NotificationCard
                key={alert.id}
                alert={alert}
                busy={transition.isPending}
                onRead={() => { transition.mutate({ alertId: alert.id, action: "read" }); }}
                onAcknowledge={() => { transition.mutate({ alertId: alert.id, action: "acknowledge" }); }}
                onResolve={() => { transition.mutate({ alertId: alert.id, action: "resolve" }); }}
              />
            ))}
            {visibleAlerts.length === 0 ? (
              <li className="text-sm text-ink-300">Nothing here — all quiet.</li>
            ) : null}
          </ul>
        )}
      </section>

      <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Alert rules">
        <h2 className="text-sm font-semibold text-ink-100">Alert rules</h2>
        <p className="mt-1 text-xs text-ink-300">
          Thresholds, severity and cool-downs — the owner tunes what fires and
          how often.
        </p>
        {rules.isLoading ? (
          <p className="mt-3 text-sm text-ink-300">Loading rules…</p>
        ) : rules.isError ? (
          <p role="alert" className="mt-3 rounded-md border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">
            {messageOf(rules.error)}
          </p>
        ) : rulesData.length === 0 ? (
          <p className="mt-3 text-sm text-ink-300">No alert rules configured for this workspace yet.</p>
        ) : (
        <ul className="mt-3 flex flex-col gap-2">
          {rulesData.map((rule: AlertRuleRow) => (
            <li
              key={rule.id}
              className="flex flex-col gap-2 rounded-md border border-navy-700 p-3 md:flex-row md:items-center md:justify-between"
            >
              <div>
                <p className="text-sm text-ink-100">
                  {RULE_TYPE_LABELS[rule.rule_type] ?? rule.rule_type}
                </p>
                <p className="text-xs text-ink-300">
                  severity {rule.severity} · cool-down {String(rule.cooldown_minutes)} min
                  {rule.rule_type === "price_change" && rule.threshold_pct !== null
                    ? ` · threshold ${rule.threshold_pct}%`
                    : ""}
                  {rule.enabled ? "" : " · disabled"}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {rule.rule_type === "price_change" ? (
                  <>
                    <input
                      className="w-24 rounded-md border border-navy-600 bg-navy-800 px-2 py-1 text-xs text-ink-100"
                      value={thresholdDrafts[rule.id] ?? ""}
                      onChange={(event) => {
                        setThresholdDrafts((drafts) => ({ ...drafts, [rule.id]: event.target.value }));
                      }}
                      placeholder={rule.threshold_pct ?? "5"}
                      aria-label="Price threshold percent"
                    />
                    <button
                      type="button"
                      className={buttonClass}
                      disabled={!thresholdDrafts[rule.id] || ruleUpdate.isPending}
                      onClick={() => { ruleUpdate.mutate({
                          ruleId: rule.id,
                          changes: { threshold_pct: thresholdDrafts[rule.id] ?? "" },
                        }); }
                      }
                    >
                      Set threshold
                    </button>
                  </>
                ) : null}
                <button
                  type="button"
                  className={buttonClass}
                  onClick={() => { ruleUpdate.mutate({ ruleId: rule.id, changes: { enabled: !rule.enabled } }); }
                  }
                >
                  {rule.enabled ? "Disable" : "Enable"}
                </button>
              </div>
            </li>
          ))}
        </ul>
        )}
      </section>

      {prefs.isError ? (
        <p role="alert" className="rounded-md border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">
          Could not load notification preferences: {messageOf(prefs.error)}
        </p>
      ) : null}

      {prefsData ? (
        <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Notification preferences">
          <h2 className="text-sm font-semibold text-ink-100">Preferences</h2>
          <div className="mt-3 flex flex-col gap-3">
            <label className="flex items-center gap-2 text-sm text-ink-200">
              <input
                type="checkbox"
                checked={prefsData.email_enabled}
                onChange={(event) => { prefsUpdate.mutate({ email_enabled: event.target.checked }); }
                }
              />
              Email me (requires a configured provider — the in-app center always
              works)
            </label>
            <div className="flex flex-wrap items-center gap-2 text-xs text-ink-300">
              Minimum email severity
              <select
                className={selectClass}
                value={prefsData.minimum_severity}
                onChange={(event) => { prefsUpdate.mutate({ minimum_severity: event.target.value }); }
                }
              >
                {["info", "low", "medium", "high", "critical"].map((sev) => (
                  <option key={sev} value={sev}>
                    {sev}
                  </option>
                ))}
              </select>
            </div>
            <div className="flex flex-wrap gap-3 text-xs text-ink-300">
              {Object.entries(RULE_TYPE_LABELS).map(([type, label]) => (
                <label key={type} className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={!prefsData.muted_rule_types.includes(type)}
                    onChange={(event) => {
                      const muted = new Set(prefsData.muted_rule_types);
                      if (event.target.checked) {
                        muted.delete(type);
                      } else {
                        muted.add(type);
                      }
                      prefsUpdate.mutate({ muted_rule_types: [...muted] });
                    }}
                  />
                  {label}
                </label>
              ))}
            </div>
          </div>
        </section>
      ) : null}
    </div>
  );
}

/**
 * v10.3 advanced interaction kit — the pieces every page shares so the whole
 * product reads as one designed system, not per-page improvisation:
 *
 * - CommandPalette: the Linear/Vercel-style Ctrl+K jump box (all surfaces +
 *   the high-value actions), keyboard-first and accessible.
 * - ToastStack / pushToast: small honest confirmations for client-side
 *   actions (export started, watchlist saved) — never an alert() dialog.
 * - Sparkline: a tiny real-data trend line (renders nothing without data —
 *   the product never draws invented numbers).
 * - DeltaBadge: a signed delta chip (▲/▼) for price-gap and change columns.
 * - Skeleton: shimmer placeholders that replace "Loading…" text on the
 *   heavy pages.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";

import {
  IconActivity,
  IconBell,
  IconBox,
  IconCheck,
  IconGlobe,
  IconPlug,
  IconReport,
  IconScale,
  IconShield,
  IconSparkles,
  IconTarget,
  IconTrending,
  IconUpload,
  IconUsers,
  IconVoice,
} from "./icons";

/* ------------------------------------------------------------------ */
/* Toasts                                                              */
/* ------------------------------------------------------------------ */

export type ToastTone = "ok" | "error" | "info";

export interface Toast {
  id: number;
  title: string;
  description?: string;
  tone: ToastTone;
}

type ToastListener = (toasts: Toast[]) => void;

let _toasts: Toast[] = [];
const _toastListeners = new Set<ToastListener>();
let _toastSeq = 0;

function emitToasts() {
  for (const listener of _toastListeners) listener(_toasts);
}

/** Push a toast from anywhere (module store — no provider wiring needed). */
export function pushToast(toast: Omit<Toast, "id">): void {
  _toastSeq += 1;
  const next: Toast = { ...toast, id: _toastSeq };
  _toasts = [..._toasts, next];
  emitToasts();
  const id = next.id;
  window.setTimeout(
    () => {
      _toasts = _toasts.filter((item) => item.id !== id);
      emitToasts();
    },
    4800,
  );
}

export function ToastStack() {
  const [toasts, setToasts] = useState<Toast[]>(_toasts);
  useEffect(() => {
    _toastListeners.add(setToasts);
    return () => {
      _toastListeners.delete(setToasts);
    };
  }, []);
  if (toasts.length === 0) return null;
  return createPortal(
    <div
      aria-live="polite"
      className="pointer-events-none fixed inset-x-4 bottom-4 z-[70] flex flex-col items-center gap-2 sm:inset-x-auto sm:right-6 sm:items-end"
    >
      {toasts.map((toast) => (
        <div
          key={toast.id}
          role="status"
          className={`mp-toast pointer-events-auto flex w-full max-w-sm items-start gap-3 rounded-xl border px-4 py-3 shadow-glow sm:w-auto ${
            toast.tone === "ok"
              ? "border-emerald-700/50 bg-emerald-950/80"
              : toast.tone === "error"
                ? "border-rose-700/50 bg-rose-950/80"
                : "border-navy-600 bg-navy-850/95"
          }`}
        >
          <span
            className={`mt-0.5 shrink-0 ${
              toast.tone === "ok"
                ? "text-emerald-400"
                : toast.tone === "error"
                  ? "text-rose-400"
                  : "text-gold-300"
            }`}
            aria-hidden="true"
          >
            {toast.tone === "error" ? <IconAlertMini /> : <IconCheck size={16} />}
          </span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-ink-50">{toast.title}</p>
            {toast.description !== undefined && (
              <p className="mt-0.5 text-xs leading-relaxed text-ink-300">{toast.description}</p>
            )}
          </div>
        </div>
      ))}
    </div>,
    document.body,
  );
}

function IconAlertMini() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 8v4.5M12 16h.01" strokeLinecap="round" />
    </svg>
  );
}

/* ------------------------------------------------------------------ */
/* Sparkline (real data only)                                          */
/* ------------------------------------------------------------------ */

export function Sparkline({
  values,
  tone = "#d9b545",
  height = 34,
  width = 120,
  label,
}: {
  values: readonly number[];
  tone?: string;
  height?: number;
  width?: number;
  label?: string;
}) {
  // Never draw an invented trend: fewer than two real points renders nothing.
  if (values.length < 2) return null;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const step = width / (values.length - 1);
  const coords = values.map((value, index) => ({
    x: index * step,
    y: height - 3 - ((value - min) / span) * (height - 6),
  }));
  const points = coords.map((point) => `${point.x.toFixed(1)},${point.y.toFixed(1)}`);
  const last = coords[coords.length - 1];
  const area = `0,${height} ${points.join(" ")} ${width},${height}`;
  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={label ?? "trend"}
      className="overflow-visible"
    >
      <polygon points={area} fill={tone} opacity="0.12" />
      <polyline
        points={points.join(" ")}
        fill="none"
        stroke={tone}
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      {last !== undefined && (
        <circle
          cx={last.x}
          cy={last.y}
          r="2.4"
          fill={tone}
          stroke="rgba(6,11,22,0.9)"
          strokeWidth="1"
        />
      )}
    </svg>
  );
}

/* ------------------------------------------------------------------ */
/* DeltaBadge                                                          */
/* ------------------------------------------------------------------ */

export function DeltaBadge({
  value,
  goodWhen = "down",
  suffix = "%",
}: {
  /** The signed delta, already in display units (e.g. -12.4 = 12.4% cheaper). */
  value: number | null | undefined;
  goodWhen?: "up" | "down";
  suffix?: string;
}) {
  if (value === null || value === undefined || !Number.isFinite(value) || value === 0) {
    return <span className="mp-chip">· 0{suffix}</span>;
  }
  const rounded = Math.abs(value) >= 10 ? Math.round(value) : Math.round(value * 10) / 10;
  const up = value > 0;
  const good = (up && goodWhen === "up") || (!up && goodWhen === "down");
  const arrow = up ? "▲" : "▼";
  return (
    <span
      className={`mp-chip ${good ? "mp-chip--ok" : "mp-chip--bad"}`}
      title={`${arrow} ${String(Math.abs(rounded))}${suffix}`}
    >
      {arrow} {String(Math.abs(rounded))}
      {suffix}
    </span>
  );
}

/* ------------------------------------------------------------------ */
/* Skeletons                                                           */
/* ------------------------------------------------------------------ */

export function Skeleton({ className = "" }: { className?: string }) {
  return <div aria-hidden="true" className={`mp-skeleton ${className}`} />;
}

export function SkeletonCards({ count = 3, className = "" }: { count?: number; className?: string }) {
  return (
    <div role="status" aria-label="Loading" className={`grid gap-3 sm:grid-cols-2 lg:grid-cols-3 ${className}`}>
      {Array.from({ length: count }, (_, index) => (
        <div key={index} className="mp-card p-4">
          <Skeleton className="h-3 w-24" />
          <Skeleton className="mt-3 h-7 w-32" />
          <Skeleton className="mt-4 h-2.5 w-full" />
          <Skeleton className="mt-2 h-2.5 w-2/3" />
        </div>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Command palette (Ctrl/⌘ + K)                                        */
/* ------------------------------------------------------------------ */

interface PaletteEntry {
  to: string;
  label: string;
  hint: string;
  icon: React.ReactNode;
  keywords: string;
}

const PALETTE_ENTRIES: PaletteEntry[] = [
  { to: "/", label: "Overview", hint: "Command center", icon: <IconPulseMini />, keywords: "dashboard kpi health home" },
  { to: "/catalogue", label: "Catalogue", hint: "Products & categories", icon: <IconBox />, keywords: "products items stock watchlist export" },
  { to: "/imports", label: "Import", hint: "Bulk upload & runs", icon: <IconUpload />, keywords: "csv upload bulk" },
  { to: "/competitors", label: "Competitors", hint: "Register & discovery", icon: <IconScale />, keywords: "rivals discover add approve" },
  { to: "/price-intelligence", label: "Price intelligence", hint: "Gaps & history", icon: <IconTrending />, keywords: "prices gaps compare repricing export" },
  { to: "/trends", label: "Global trends", hint: "Signals & news", icon: <IconGlobe />, keywords: "signals market news" },
  { to: "/voice", label: "Customer voice", hint: "Feedback themes", icon: <IconVoice />, keywords: "feedback complaints themes discover" },
  { to: "/opportunities", label: "Opportunities", hint: "Scored demand gaps", icon: <IconTarget />, keywords: "demand gaps scores export" },
  { to: "/analyst", label: "AI Analyst", hint: "Ask with citations", icon: <IconSparkles />, keywords: "ai chat ask question agent" },
  { to: "/notifications", label: "Notifications", hint: "Alerts & rules", icon: <IconBell />, keywords: "alerts severity unread mark read" },
  { to: "/reports", label: "Reports", hint: "Saved snapshots", icon: <IconReport />, keywords: "reports snapshots history" },
  { to: "/sources", label: "Sources", hint: "Connectors & sync", icon: <IconPlug />, keywords: "connectors web api sync schedule" },
  { to: "/monitoring", label: "Monitoring", hint: "Collection runs", icon: <IconActivity />, keywords: "runs workers queue" },
  { to: "/members", label: "Members", hint: "Team & roles", icon: <IconUsers />, keywords: "team roles invite" },
  { to: "/status", label: "System status", hint: "Platform health", icon: <IconShield />, keywords: "health uptime live" },
];

function IconPulseMini() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
      <path d="M3 12h4l2.5-6 4 12 2.5-6h5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function scoreEntry(entry: PaletteEntry, query: string): number {
  const q = query.trim().toLowerCase();
  if (q === "") return 1;
  const haystack = `${entry.label} ${entry.hint} ${entry.keywords}`.toLowerCase();
  if (haystack.includes(q)) return entry.label.toLowerCase().startsWith(q) ? 3 : 2;
  // subsequence match ("ci" still finds "Price intelligence")
  let index = 0;
  for (const char of q) {
    index = haystack.indexOf(char, index);
    if (index < 0) return 0;
    index += 1;
  }
  return 1;
}

export function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLUListElement>(null);

  const results = useMemo(() => {
    return PALETTE_ENTRIES.map((entry) => ({ entry, score: scoreEntry(entry, query) }))
      .filter((item) => item.score > 0)
      .sort((a, b) => b.score - a.score)
      .map((item) => item.entry);
  }, [query]);

  useEffect(() => {
    if (!open) {
      setQuery("");
      setActiveIndex(0);
      return;
    }
    // let the portal paint before grabbing focus
    const id = window.setTimeout(() => inputRef.current?.focus(), 10);
    return () => window.clearTimeout(id);
  }, [open]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query]);

  useEffect(() => {
    const node = listRef.current?.children[activeIndex] as HTMLElement | undefined;
    node?.scrollIntoView({ block: "nearest" });
  }, [activeIndex]);

  if (!open) return null;

  function go(entry: PaletteEntry) {
    onClose();
    void navigate(entry.to);
  }

  function onKeyDown(event: React.KeyboardEvent) {
    if (event.key === "Escape") {
      event.preventDefault();
      onClose();
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      setActiveIndex((index) => Math.min(index + 1, results.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveIndex((index) => Math.max(index - 1, 0));
    } else if (event.key === "Enter") {
      event.preventDefault();
      const entry = results[activeIndex];
      if (entry) go(entry);
    }
  }

  return createPortal(
    <div
      className="fixed inset-0 z-[80] flex items-start justify-center px-4 pt-[12vh]"
      role="dialog"
      aria-modal="true"
      aria-label="Command palette"
      onKeyDown={onKeyDown}
      onClick={onClose}
    >
      <div className="absolute inset-0 bg-navy-950/80 backdrop-blur-sm" aria-hidden="true" />
      <div
        className="mp-palette relative w-full max-w-xl overflow-hidden rounded-2xl border border-navy-600 bg-navy-900 shadow-glow"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-center gap-3 border-b border-navy-700 px-4 py-3">
          <span className="text-gold-300" aria-hidden="true">
            <IconTrending size={16} />
          </span>
          <input
            ref={inputRef}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Jump to a page or action…"
            aria-label="Search pages and actions"
            className="w-full bg-transparent text-sm text-ink-50 outline-none placeholder:text-ink-500"
          />
          <kbd className="mp-kbd">Esc</kbd>
        </div>
        <ul ref={listRef} role="listbox" aria-label="Pages" className="max-h-[46vh] overflow-y-auto p-2">
          {results.length === 0 && (
            <li className="px-3 py-6 text-center text-sm text-ink-400">
              Nothing matches “{query}”. Try “price”, “alerts” or “analyst”.
            </li>
          )}
          {results.map((entry, index) => (
            <li key={entry.to} role="option" aria-selected={index === activeIndex}>
              <button
                type="button"
                className={`mp-palette-item flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left ${
                  index === activeIndex ? "is-active" : ""
                }`}
                onMouseEnter={() => setActiveIndex(index)}
                onClick={() => go(entry)}
              >
                <span className="text-ink-300" aria-hidden="true">{entry.icon}</span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium text-ink-50">{entry.label}</span>
                  <span className="block truncate text-[11px] text-ink-400">{entry.hint}</span>
                </span>
                <kbd className="mp-kbd">↵</kbd>
              </button>
            </li>
          ))}
        </ul>
        <div className="flex items-center justify-between border-t border-navy-700 px-4 py-2 text-[11px] text-ink-500">
          <span>↑↓ navigate · ↵ open · Esc close</span>
          <span>MarketPulse command palette</span>
        </div>
      </div>
    </div>,
    document.body,
  );
}

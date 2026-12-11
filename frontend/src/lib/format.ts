/**
 * The one place the whole app formats money, numbers and dates.
 *
 * Before v9.7.3 every page rolled its own formatting: three different
 * currency layouts ("1299 USD", "USD 1299.00", "USD 1299"), five different
 * date layouts, and a `messageOf` error helper copy-pasted into twelve files.
 * Format drift between pages reads as unprofessional faster than any other
 * defect, so every page imports from here.
 */

/** Pull a human sentence out of any thrown/fetched error shape. */
export function messageOf(error: unknown): string {
  if (error && typeof error === "object" && "message" in error) {
    const message = (error as { message?: unknown }).message;
    if (typeof message === "string" && message.trim()) return message;
  }
  if (error instanceof Error && error.message) return error.message;
  if (typeof error === "string" && error.trim()) return error;
  return "Something went wrong. Please try again.";
}

const MONEY = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

function withCurrencyCode(amount: string, currency: string): string {
  // Intl renders "USD 1,299.00" as "$1,299.00" — keep the explicit code so a
  // multi-currency workspace never confuses USD and ETB of the same number.
  return `${currency} ${amount}`;
}

/** "USD 1,299.00" — one layout for every money figure in the app. */
export function formatMoney(value: number | string | null | undefined, currency?: string): string {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = typeof value === "string" ? Number(value) : value;
  if (!Number.isFinite(numeric)) return typeof value === "string" ? value : "—";
  const code = (currency ?? "USD").toUpperCase();
  let amount: string;
  try {
    amount = new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: code,
      currencyDisplay: "code",
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(numeric);
  } catch {
    amount = withCurrencyCode(MONEY.format(numeric), code);
  }
  // currencyDisplay:"code" already yields "USD 1,299.00" on modern engines;
  // the guard keeps older engines on the manual prefix instead of a bare "$".
  return amount.includes(code) ? amount : withCurrencyCode(MONEY.format(numeric), code);
}

/** "1,299.00" — bare numeric amount, for tables already labelled with a currency. */
export function formatAmount(value: number | string | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = typeof value === "string" ? Number(value) : value;
  if (!Number.isFinite(numeric)) return typeof value === "string" ? value : "—";
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(numeric);
}

/** "12,483" — thousands separators for counts and scores. */
export function formatNumber(value: number | string | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = typeof value === "string" ? Number(value) : value;
  if (!Number.isFinite(numeric)) return typeof value === "string" ? value : "—";
  return new Intl.NumberFormat("en-US").format(numeric);
}

/** "0.82" → "82%" — one percent layout for shares and confidence scores. */
export function formatPercent(value: number | string | null | undefined, digits = 0): string {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = typeof value === "string" ? Number(value) : value;
  if (!Number.isFinite(numeric)) return "—";
  return `${(numeric * 100).toFixed(digits)}%`;
}

function toDate(value: string | Date | null | undefined): Date | null {
  if (!value) return null;
  const date = value instanceof Date ? value : new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

/**
 * "Dec 9, 2026" — one layout for every date-only figure.
 *
 * The optional `opts.timeZone` pins the rendering zone: the unit tests pass
 * "UTC" so exact-value assertions hold on machines in ANY timezone (the
 * v9.7.3 installer gate flaked on a UTC+3 Windows box because toLocale*
 * rendered the viewer's local day). The UI omits the option on purpose —
 * showing the viewer's local time is the correct product behavior.
 */
export function formatDate(
  value: string | Date | null | undefined,
  opts?: { timeZone?: string },
): string {
  const date = toDate(value);
  if (!date) return "—";
  const options: Intl.DateTimeFormatOptions = {
    year: "numeric",
    month: "short",
    day: "numeric",
  };
  if (opts?.timeZone) options.timeZone = opts.timeZone;
  return date.toLocaleDateString("en-US", options);
}

/** "Dec 9, 2026, 14:32" — one layout for every timestamp. See formatDate. */
export function formatDateTime(
  value: string | Date | null | undefined,
  opts?: { timeZone?: string },
): string {
  const date = toDate(value);
  if (!date) return "—";
  const options: Intl.DateTimeFormatOptions = {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  };
  if (opts?.timeZone) options.timeZone = opts.timeZone;
  return date.toLocaleString("en-US", options);
}

/** "3h ago" / "2d ago" — relative freshness the dashboards lean on. */
export function formatRelative(value: string | Date | null | undefined, now?: Date): string {
  const date = toDate(value);
  if (!date) return "—";
  const reference = now ?? new Date();
  const seconds = Math.round((reference.getTime() - date.getTime()) / 1000);
  if (seconds < 45) return "just now";
  if (seconds < 90) return "1m ago";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${String(minutes)}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${String(hours)}h ago`;
  const days = Math.round(hours / 24);
  if (days < 30) return `${String(days)}d ago`;
  return formatDate(date);
}

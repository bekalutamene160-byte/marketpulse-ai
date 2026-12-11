/**
 * Safe stringification helpers for JSONB-ish API values.
 *
 * Several API payloads carry `Record<string, unknown>` evidence/metadata
 * objects (e.g. competitor discovery evidence, trend sample metadata). The
 * type-checked ESLint rules correctly reject interpolating `unknown` into
 * template literals (an object would render as "[object Object]"), so every
 * read from those records goes through these helpers.
 */

/** Coerce an unknown JSONB value to a display string ("" when absent). */
export function jsonbString(value: unknown, fallback = ""): string {
  if (value === null || value === undefined) {
    return fallback;
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return fallback;
}

/** Read a nested string field from a possibly-null evidence record. */
export function evidenceField(
  evidence: Record<string, unknown> | null | undefined,
  key: string,
  fallback: string,
): string {
  const value = evidence?.[key];
  return jsonbString(value, fallback);
}

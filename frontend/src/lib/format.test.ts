import { describe, expect, it } from "vitest";

import {
  formatAmount,
  formatDate,
  formatDateTime,
  formatMoney,
  formatNumber,
  formatPercent,
  formatRelative,
  messageOf,
} from "./format";

describe("messageOf", () => {
  it("unwraps an API error message", () => {
    expect(messageOf({ message: "Not found for this organization." })).toBe(
      "Not found for this organization.",
    );
  });
  it("unwraps a plain Error", () => {
    expect(messageOf(new Error("network down"))).toBe("network down");
  });
  it("accepts a bare string and falls back honestly", () => {
    expect(messageOf("timeout")).toBe("timeout");
    expect(messageOf(undefined)).toBe("Something went wrong. Please try again.");
    expect(messageOf({})).toBe("Something went wrong. Please try again.");
  });
});

describe("formatMoney", () => {
  it("renders one canonical layout with the currency code", () => {
    expect(formatMoney(1299, "USD")).toMatch(/USD/);
    expect(formatMoney(1299, "USD")).toMatch(/1,299\.00/);
    expect(formatMoney("499.5", "ETB")).toMatch(/ETB/);
  });
  it("handles null, blank and non-numeric values", () => {
    expect(formatMoney(null)).toBe("—");
    expect(formatMoney(undefined)).toBe("—");
    expect(formatMoney("")).toBe("—");
    expect(formatMoney("n/a", "USD")).toBe("n/a");
  });
});

describe("formatAmount / formatNumber / formatPercent", () => {
  it("separates thousands", () => {
    expect(formatAmount(1299.5)).toBe("1,299.50");
    expect(formatNumber(12483)).toBe("12,483");
    expect(formatNumber(null)).toBe("—");
  });
  it("renders percent shares", () => {
    expect(formatPercent(0.82)).toBe("82%");
    expect(formatPercent(0.826, 1)).toBe("82.6%");
  });
});

describe("dates", () => {
  it("formats date-only values", () => {
    // timeZone is pinned to UTC so exact-value assertions hold on machines in
    // ANY timezone (the installer gate failed on a UTC+3 Windows box because
    // toLocale* rendered the viewer's local day). 23:30Z is still Dec 9 in
    // UTC but already Dec 10 in UTC+3 — a deliberate discriminator.
    expect(formatDate("2026-12-09T23:30:00Z", { timeZone: "UTC" })).toMatch(
      /Dec 9, 2026/,
    );
    expect(formatDate(null)).toBe("—");
    expect(formatDate("not-a-date")).toBe("—");
  });
  it("formats timestamps with time", () => {
    const shown = formatDateTime("2026-12-09T14:32:00Z", { timeZone: "UTC" });
    expect(shown).toMatch(/Dec 9, 2026/);
    expect(shown).toMatch(/14:32/);
    expect(shown).toBe("Dec 9, 2026, 14:32");
  });
  it("renders the viewer's local zone with the same canonical shape", () => {
    // No timeZone → the viewer's local zone by design. Assert the SHAPE only,
    // never absolute numbers, so this holds on every machine and timezone.
    expect(formatDateTime("2026-12-09T14:32:00Z")).toMatch(
      /^\w{3} \d{1,2}, \d{4}, \d{2}:\d{2}$/,
    );
  });
  it("renders relative freshness", () => {
    const now = new Date("2026-12-09T12:00:00Z");
    expect(formatRelative("2026-12-09T11:59:50Z", now)).toBe("just now");
    expect(formatRelative("2026-12-09T11:30:00Z", now)).toBe("30m ago");
    expect(formatRelative("2026-12-09T06:00:00Z", now)).toBe("6h ago");
    expect(formatRelative("2026-12-07T12:00:00Z", now)).toBe("2d ago");
  });
});

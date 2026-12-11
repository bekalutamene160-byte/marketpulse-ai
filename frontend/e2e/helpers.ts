/**
 * Shared helpers for the browser walkthrough (v8.2: the manual demo as a
 * machine-checked release gate).
 *
 * Every helper drives the SAME controls a human uses in docs/LIVE_DEMO_GUIDE.md
 * — labels and visible button text first (getByLabel/getByRole), so the suite
 * fails loudly if the UI loses its accessible names. Nothing here talks to the
 * MarketPulse API directly: the gate exists to prove the UI works end to end.
 */

import { expect, type Page } from "@playwright/test";

/**
 * The walkthrough password (>= 12 characters, per the register form's policy —
 * the server re-validates independently). It is a demo-gate fixture, never a
 * real credential.
 */
export const WALKTHROUGH_PASSWORD = "demo-gate-2026-walkthrough";

/** A fresh, collision-free owner email — every run registers a NEW organization. */
export function uniqueEmail(): string {
  const stamp = Date.now().toString(36);
  return `owner-${stamp}@walkthrough.example`;
}

/** A fresh organization name; the server derives and uniquifies slugs from it. */
export function uniqueOrgName(): string {
  const stamp = Date.now().toString(36);
  return `NexaTech walkthrough ${stamp}`;
}

/**
 * Register a brand-new owner + organization through the UI (guide §2) and wait
 * until the signed-in Overview actually renders the org — registration sets
 * HttpOnly cookies, so a visible Overview is the real proof the session stuck.
 */
export async function registerOrg(
  page: Page,
  email: string,
  organizationName: string,
): Promise<void> {
  await page.goto("/register");
  await page.getByLabel("Organization name").fill(organizationName);
  await page.getByLabel("Work email").fill(email);
  await page.getByLabel("Password").fill(WALKTHROUGH_PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: organizationName })).toBeVisible();
}

/** Sign out through the sidebar control; the shell bounces to /login. */
export async function logout(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login$/);
}

/** Sign back in through the UI (guide §2: "register ... login"). */
export async function login(page: Page, email: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(WALKTHROUGH_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  // The shell's navigation is the stable "you are in" signal (the Overview
  // header shows the org name, which varies per run).
  await expect(page.getByRole("link", { name: "Overview" })).toBeVisible();
}

/**
 * Wait for async backend work (worker runs, webhook receipts, alerts) the way
 * the demo's human does: refresh and look again. The SPA caches server lists
 * for 30 s (providers.tsx staleTime), so a locator retry alone can stare at a
 * stale cached list forever — reloading re-mounts the queries. Every attempt
 * first asserts, then toPass retries the WHOLE block (reload included) until it
 * holds or the budget runs out.
 */
export async function expectAcrossReloads(
  page: Page,
  assertion: () => Promise<void>,
): Promise<void> {
  await expect(async () => {
    await page.reload();
    await assertion();
  }).toPass({ timeout: 60_000 });
}

/**
 * Convergence check for workflow runs on the Monitoring page: reload, filter to
 * "succeeded", and wait until exactly `expectedCount` runs of `runKind` (e.g.
 * /api\.sync/, /api\.reconcile/) are visible. Used after each exit-gate step —
 * a succeeded run is the proof its observation really landed.
 */
export async function awaitWorkflowRuns(
  page: Page,
  runKind: RegExp,
  expectedCount: number,
): Promise<void> {
  await expect(async () => {
    await page.reload();
    await page.getByRole("combobox", { name: "Filter runs by status" }).selectOption("succeeded");
    await expect(page.getByRole("button", { name: runKind })).toHaveCount(expectedCount);
  }).toPass({ timeout: 120_000 });
}

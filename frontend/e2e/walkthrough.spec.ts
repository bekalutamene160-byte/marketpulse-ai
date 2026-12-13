/**
 * v8.2: the browser walkthrough as a machine-checked release gate.
 *
 * This file replays docs/LIVE_DEMO_GUIDE.md step by step — the same clicks a
 * human makes in the demo — so "green unit tests, broken demo" can never ship.
 * ONE stateful test in walkthrough order (playwright.config.ts pins
 * fullyParallel: false / workers: 1), because every step feeds the next:
 *
 *   §2 register a fresh org → sign out → login
 *   §3 create the category ("NexaTech laptops")
 *   §4 connect the NexaTech store, copy the one-time webhook secret, inspect, approve
 *   §5 register the webhook in the STORE's admin (browser, second tab)
 *      + CSV import via the Import page (the owner's product feed)
 *   §6 THE EXIT GATE — two price changes in the store, each delivering a signed
 *      webhook: 1200.00 → 1080.00 (baseline sync first), then 1080.00 → 999.00 (-7.5%)
 *   assert: 2 webhook receipts accepted · 2 succeeded api.reconcile runs · the
 *   "Your catalogue changed: 1080.00 → 999.00 USD (-7.5%)" alert · Monitoring
 *   "System status" panel · the catalogue carrying the new current price.
 *
 * Everything is driven through accessible names (getByRole/getByLabel) — the
 * only data-testids in the stack live in the demo store's admin form, whose
 * HTML labels are not programmatically associated (nexatech_store/main.py).
 * The two store-side POSTs (price baseline, price changes) use request.post()
 * on purpose: they are the SHOP OWNER's action in the STORE's admin, not
 * MarketPulse UI, and the endpoint is the same /admin/price-change the admin's
 * "Change price" button submits (nexatech_store/main.py).
 *
 * Prerequisites (nothing is auto-started — see playwright.config.ts):
 *   start_demo.cmd    (API :8000 + worker + store :8901 + Vite :5173)
 *   npx playwright install chromium   # once per machine
 * Run:  npm run e2e   (or interactively:  npm run e2e:ui)
 */

import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import {
  awaitWorkflowRuns,
  expectAcrossReloads,
  login,
  logout,
  registerOrg,
  uniqueEmail,
  uniqueOrgName,
} from "./helpers";

/** The demo store from the guide (Terminal 3 / start_demo.cmd). */
const STORE_BASE_URL = "http://localhost:8901";
const storeEnvPath = resolve(process.cwd(), "../nexatech-store/.env");
const storeEnv = readFileSync(storeEnvPath, "utf8");
const storeAdminPassword = storeEnv
  .split(/\r?\n/)
  .find((line) => line.startsWith("NEXATECH_ADMIN_PASSWORD="))
  ?.slice("NEXATECH_ADMIN_PASSWORD=".length)
  .trim();
if (!storeAdminPassword || storeAdminPassword.length < 20) {
  throw new Error(`Missing secure NexaTech admin password in ${storeEnvPath}; run start_demo.cmd first.`);
}
const storeAdminAuth = `Basic ${Buffer.from(`admin:${storeAdminPassword}`).toString("base64")}`;
const storeAdminHeaders = { Authorization: storeAdminAuth, Origin: STORE_BASE_URL };
/** The store's fixed demo consumer credentials (nexatech_store/store.py). */
const STORE_CONSUMER_KEY = "ck_nexatech_demo";
const STORE_CONSUMER_SECRET = "cs_nexatech_demo";
/** The store's seeded WooCommerce id for "NexaBook Pro 15" ($1200.00). */
const NEXABOOK_ID = "42";
/** The guide's §3 category. */
const CATEGORY_NAME = "NexaTech laptops";
const CATEGORY_SLUG = "nexatech-laptops"; // what the UI's slug auto-derivation yields
/** The guide's §4 connection name (also the card heading and row button text). */
const SOURCE_NAME = "NexaTech demo store";

test("the LIVE_DEMO_GUIDE walkthrough, replayed end to end", async ({ page, request }) => {
  // --- §2: a fresh owner + organization, then prove LOGIN works too ----------
  const email = uniqueEmail();
  const organizationName = uniqueOrgName();
  await registerOrg(page, email, organizationName);
  await logout(page);
  await login(page, email);
  await expect(page.getByRole("heading", { name: organizationName })).toBeVisible();

  // --- §3: create the category the store's products validate against --------
  await page.getByRole("link", { name: "Catalogue" }).click();
  await page.getByRole("button", { name: "New category" }).click();
  await page.getByLabel("Display name").fill(CATEGORY_NAME);
  // The slug derives from the name until edited by hand (CataloguePage) —
  // assert the derivation instead of retyping it.
  await expect(page.getByLabel("Slug")).toHaveValue(CATEGORY_SLUG);
  await page.getByRole("button", { name: "Create category" }).click();
  // Success closes the form; the filter select now offers the category.
  await expect(page.getByRole("button", { name: "New category" })).toBeVisible();
  const categoryFilter = page.getByLabel("Category", { exact: true });
  await expect(categoryFilter.locator("option").filter({ hasText: CATEGORY_NAME })).toHaveCount(1);

  // --- §4: connect the NexaTech store (WooCommerce-shaped) -------------------
  await page.getByRole("link", { name: "Sources" }).click();
  await page.getByLabel("Store name").fill(SOURCE_NAME);
  await page.getByLabel("Store base URL").fill(STORE_BASE_URL);
  await page.getByLabel("Consumer key").fill(STORE_CONSUMER_KEY);
  await page.getByLabel("Consumer secret").fill(STORE_CONSUMER_SECRET);
  await page.getByRole("button", { name: "Connect", exact: true }).click();

  // The connect card shows the delivery URL and the one-time secret EXACTLY
  // ONCE (FR-014). A human copies them into the store admin; we read them and
  // paste them in §5 below — the same hand-off, just machine-checked.
  const setupCard = page.locator("section").filter({
    has: page.getByRole("heading", { name: `${SOURCE_NAME} connected — webhook setup` }),
  });
  await expect(setupCard).toBeVisible();
  const deliveryUrl = await setupCard
    .locator("p.font-mono")
    .filter({ hasText: "/api/v1/webhooks/woocommerce/" })
    .innerText();
  const webhookSecret = await setupCard.locator("p.font-mono.text-amber-200").innerText();

  // The guide assumes the store sits at its seed price. The store's state
  // PERSISTS in data/store_state.json across demo runs, so the gate first pins
  // the baseline. On a retry the store may still hold hooks from the previous
  // attempt (they deliver to THAT attempt's source — a different organization,
  // so this run's receipts stay clean either way); only the save is asserted.
  const baseline = await request.post(`${STORE_BASE_URL}/admin/price-change`, {
    form: { product_id: NEXABOOK_ID, price: "1200.00" },
    headers: storeAdminHeaders,
  });
  expect(baseline.status()).toBe(200);
  expect(await baseline.text()).toContain("Price saved");

  // Back in the connect card: inspect (the honesty report), then approve —
  // the gate that binds collection to the category.
  await setupCard.getByRole("button", { name: "Inspect store" }).click();
  await expect(setupCard.getByText("demo data labelled")).toBeVisible();
  await setupCard
    .getByRole("combobox", { name: "Category for API collection" })
    .selectOption({ label: CATEGORY_NAME });
  await setupCard.getByRole("button", { name: "Approve", exact: true }).click();

  // The API-store card below the forms carries the lifecycle from here.
  const sourceCard = page.locator("section").filter({
    has: page.getByRole("button", { name: SOURCE_NAME, exact: true }),
  });
  await expect(sourceCard.getByText("approved", { exact: true })).toBeVisible();

  // --- §5: register the webhook in the STORE's admin (second browser tab) ---
  const storeAdmin = await page.context().newPage();
  await storeAdmin.setExtraHTTPHeaders({ Authorization: storeAdminAuth });
  await storeAdmin.goto(`${STORE_BASE_URL}/admin`);
  // The store admin's <label>s are decorative (no for/id), so its form controls
  // carry data-testid attributes (added in nexatech_store/main.py).
  await storeAdmin.getByTestId("webhook-url-input").fill(deliveryUrl);
  await storeAdmin.getByTestId("webhook-secret-input").fill(webhookSecret);
  await storeAdmin.getByTestId("webhook-topic-select").selectOption("product.updated");
  await storeAdmin.getByRole("button", { name: "Register webhook" }).click();
  // The form redirects back to /admin; the hook row now shows the delivery URL.
  await expect(storeAdmin.getByRole("cell", { name: deliveryUrl })).toBeVisible();
  await storeAdmin.close();

  // --- the owner's product feed: CSV import (upload → map → preview → commit)
  await page.getByRole("link", { name: "Import" }).click();
  // Wait for the DESTINATION page before resolving any locator: the SPA
  // navigation is async, and getByLabel("Source") would otherwise match the
  // PREVIOUS page's "AI summary — Sources" region (substring label match)
  // while /import is still mounting — a race that fails instantly, not with
  // a timeout. The Import page's own h1 is the arrival marker.
  await expect(page.getByRole("heading", { name: "Import CSV", level: 1 })).toBeVisible();
  await page.getByLabel("Source").selectOption({ label: `${SOURCE_NAME} (api)` });
  await page
    .getByLabel("Category (defines the attribute fields)")
    .selectOption({ label: CATEGORY_NAME });
  // The walkthrough's feed is created right here — two rows, six columns.
  const feed = [
    "product_name,brand,external_id,price,currency,availability",
    "Walkthrough Laptop 14,CSV Labs,CSV-LAP-14,1599.00,USD,in_stock",
    "Walkthrough Laptop 16,CSV Labs,CSV-LAP-16,1899.00,USD,in_stock",
  ].join("\n");
  await page
    .getByLabel("CSV file (.csv, UTF-8; max 5 MB / 5000 rows)")
    .setInputFiles({
      name: "walkthrough-feed.csv",
      mimeType: "text/csv",
      buffer: Buffer.from(feed, "utf8"),
    });
  await page.getByRole("button", { name: "Upload & inspect" }).click();
  await expect(page.getByText("2 data rows, 6 columns")).toBeVisible();
  // The mapping selects prefill from header names; pin the five that matter.
  await page.getByLabel("Product name (required)").selectOption("product_name");
  await page.getByLabel("Brand (required)").selectOption("brand");
  await page.getByLabel("External ID (SKU)").selectOption("external_id");
  await page.getByLabel("Price", { exact: true }).selectOption("price");
  await page.getByLabel("Currency", { exact: true }).selectOption("currency");
  await page.getByRole("button", { name: "Preview (validate all rows)" }).click();
  await expect(page.getByText("2 of 2 rows would be accepted")).toBeVisible();
  await page.getByRole("button", { name: "Commit import" }).click();
  await expect(page.getByRole("heading", { name: "Import committed" })).toBeVisible();

  // --- §6 setup: the baseline sync (the $1200.00 observation) ----------------
  await page.getByRole("link", { name: "Sources" }).click();
  await page.getByRole("button", { name: SOURCE_NAME, exact: true }).click();
  await sourceCard.getByRole("button", { name: "Sync catalogue" }).click();

  await page.getByRole("link", { name: "Monitoring" }).click();
  // The SPA caches lists for 30 s (providers.tsx staleTime), and the worker
  // processes runs asynchronously — so the gate refreshes the page and retries,
  // exactly what a human staring at Monitoring would do.
  await awaitWorkflowRuns(page, /api\.sync/, 1);

  // --- §6 THE EXIT GATE, delivery 1: 1200.00 → 1080.00 (-10%) ---------------
  const firstChange = await request.post(`${STORE_BASE_URL}/admin/price-change`, {
    form: { product_id: NEXABOOK_ID, price: "1080.00" },
    headers: storeAdminHeaders,
  });
  expect(firstChange.status()).toBe(200);
  expect(await firstChange.text()).toContain("delivered (HTTP 202)");
  // CRITICAL ordering: wait until the FIRST reconcile actually imported 1080
  // before changing the price again. Deliveries are async (worker outbox), and
  // a reconcile always RE-FETCHES the product's CURRENT store price — issuing
  // the second change too early could make both runs observe 999.00 and the
  // 1080.00 → 999.00 (-7.5%) alert would never exist.
  await awaitWorkflowRuns(page, /api\.reconcile/, 1);

  // --- §6 THE EXIT GATE, delivery 2: 1080.00 → 999.00 (-7.5%) ---------------
  const secondChange = await request.post(`${STORE_BASE_URL}/admin/price-change`, {
    form: { product_id: NEXABOOK_ID, price: "999.00" },
    headers: storeAdminHeaders,
  });
  expect(secondChange.status()).toBe(200);
  expect(await secondChange.text()).toContain("delivered (HTTP 202)");
  await awaitWorkflowRuns(page, /api\.reconcile/, 2);

  // --- §6 "see it everywhere": webhook receipts on the Sources card ----------
  await page.getByRole("link", { name: "Sources" }).click();
  await expectAcrossReloads(page, async () => {
    await page.getByRole("button", { name: SOURCE_NAME, exact: true }).click();
    const receipts = sourceCard
      .getByRole("listitem")
      .filter({ hasText: "product.updated" });
    await expect(receipts).toHaveCount(2); // one delivery per price change
    await expect(receipts.getByText("accepted", { exact: true })).toHaveCount(2);
  });

  // --- §6 "see it everywhere": the alert on Notifications --------------------
  await page.getByRole("link", { name: "Notifications" }).click();
  const alert = page.getByRole("button", {
    name: /Your catalogue changed: 1080\.00 → 999\.00 USD \(-7\.5%\)/,
  });
  await expectAcrossReloads(page, async () => {
    await expect(alert).toBeVisible();
  });
  // Expand the §12.3 evidence: the change line and the naming of the source.
  await alert.click();
  const evidence = page.locator("dl");
  await expect(
    evidence.locator("dd").filter({ hasText: "1080.00 → 999.00 USD" }),
  ).toHaveCount(1);
  await expect(evidence.locator("dd").filter({ hasText: SOURCE_NAME })).toHaveCount(1);

  // --- the catalogue carries the new current price --------------------------
  await page.getByRole("link", { name: "Catalogue" }).click();
  await categoryFilter.selectOption({ label: CATEGORY_NAME });
  await expect(page.getByRole("link", { name: "NexaBook Pro 15" })).toBeVisible();
  // v10 UI formats prices with the currency CODE first ("USD 999.00"); the
  // alert/evidence strings above stay "999.00 USD" because the BACKEND
  // composes them. Assert each in the format its own layer renders.
  await expect(page.getByRole("cell", { name: "USD 999.00" })).toBeVisible();

  // --- the Monitoring "System status" panel answers with real checks --------
  await page.getByRole("link", { name: "Monitoring" }).click();
  const statusSection = page
    .locator("section")
    .filter({ has: page.getByRole("heading", { name: "System status" }) });
  await expect(statusSection).toBeVisible();
  // The section renders one plain-language row per check once loaded — the
  // gate only proves the panel is live, not that every check is green (an
  // environment may honestly report "Attention" for things the demo does not run).
  await expect(statusSection.getByRole("listitem").first()).toBeVisible();
});

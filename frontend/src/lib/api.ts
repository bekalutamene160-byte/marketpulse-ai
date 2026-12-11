/**
 * Typed API client (Phase 2).
 *
 * Every call goes through `apiFetch`, which:
 *  - talks to RELATIVE /api paths (the Vite dev proxy forwards them to the API, so
 *    the browser sees one origin and cookies just work — blueprint 19.2 shape);
 *  - sends cookies (`credentials: "include"`) and echoes the CSRF token cookie in
 *    the `X-CSRF-Token` header on every state-changing request;
 *  - parses the one error envelope (blueprint 14.2) into `ApiError{code, message,
 *    requestId, status}` so screens can branch on stable codes;
 *  - validates response shapes at runtime: TypeScript types vanish at build time,
 *    so a type alone cannot protect the UI from an unexpected payload.
 *
 * No credentials, tokens or secrets are stored anywhere but the HttpOnly session
 * cookie the server sets (plus the readable CSRF cookie it needs for the CSRF
 * header echo). When the backend enables MP_EXPOSE_SESSION_TOKEN (local setups
 * only), the login/register response also carries the session token, which is
 * kept in sessionStorage — tab-scoped, cleared on logout, never in localStorage —
 * and sent as `Authorization: Bearer` so the app works even in a browser whose
 * cookie jar is unusable (v6 dual-mode; see backend config.py for the flag's
 * fail-closed rules).
 */

export type ProbeStatus = "ok" | "failed" | "not_configured";

export interface LiveResponse {
  status: "alive";
  service: string;
  version: string;
  environment: string;
}

export interface CheckResponse {
  status: ProbeStatus;
  required: boolean;
  latency_ms: number | null;
}

export interface ReadyResponse {
  status: "ready" | "not_ready";
  checks: Record<string, CheckResponse>;
}

// --- Phase 2 domain types (mirror backend api/v1/schemas) ---
export interface UserDto {
  id: string;
  email: string;
  created_at: string;
}

export interface OrganizationBrief {
  id: string;
  slug: string;
  display_name: string;
  is_demo: boolean;
}

export interface MembershipBrief {
  organization_id: string;
  slug: string;
  display_name: string;
  role: string;
}

export interface MeResponse {
  user: UserDto;
  active_organization: OrganizationBrief | null;
  memberships: MembershipBrief[];
}

export interface Organization {
  id: string;
  slug: string;
  display_name: string;
  default_market: string | null;
  timezone: string;
  base_currency: string;
  is_demo: boolean;
  created_at: string;
  updated_at: string;
}

export interface Workspace {
  id: string;
  organization_id: string;
  name: string;
  is_read_only: boolean;
  created_at: string;
  updated_at: string;
}

export interface Member {
  membership_id: string;
  user_id: string;
  email: string;
  role: string;
  status: string;
  created_at: string;
}

export interface WorkspaceCreated {
  id: string;
  organization_id: string;
  name: string;
  is_read_only: boolean;
}

/** The stable error envelope every failure uses (blueprint 14.2). */
/**
 * Absolute API base (Render production): the static frontend and the API are
 * DIFFERENT origins in production, so relative /api/v1 paths would hit the
 * static host and 404. VITE_API_BASE_URL is injected at build time
 * (e.g. https://marketpulse-api.onrender.com); empty by default, which keeps
 * local dev on the Vite proxy with relative paths exactly as before.
 */
const viteEnv = import.meta.env as { readonly VITE_API_BASE_URL?: string };
const API_BASE = (viteEnv.VITE_API_BASE_URL ?? "").replace(/\/$/, "");

export class ApiError extends Error {
  readonly code: string;
  readonly requestId: string;
  readonly status: number;

  constructor(code: string, message: string, status: number, requestId: string) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
    this.requestId = requestId;
  }
}

const CSRF_COOKIE = "mp_csrf";
const CSRF_HEADER = "X-CSRF-Token";

// Dual-mode session transport (v6). Primary: the HttpOnly `mp_session` cookie
// (same-origin via the Vite dev proxy; CSRF-bound). Fallback: the session token
// returned in the login/register body when the backend has MP_EXPOSE_SESSION_TOKEN
// enabled — kept in sessionStorage (cleared when the tab closes, never localStorage)
// and sent as `Authorization: Bearer` on every call. This covers browsers whose
// cookie jar cannot hold a session (blocked, wiped by policy, poisoned by malformed
// leftovers): the server accepts either transport, header first.
const SESSION_TOKEN_KEY = "mp_session_token";

export function storedSessionToken(): string | null {
  try {
    return sessionStorage.getItem(SESSION_TOKEN_KEY);
  } catch {
    return null; // storage disabled: cookie mode only
  }
}

function saveSessionToken(token: unknown): void {
  if (typeof token === "string" && token.length > 0) {
    try {
      sessionStorage.setItem(SESSION_TOKEN_KEY, token);
    } catch {
      // storage disabled: the cookie transport still works
    }
  }
}

function clearSessionToken(): void {
  try {
    sessionStorage.removeItem(SESSION_TOKEN_KEY);
  } catch {
    // nothing to clear
  }
}

function csrfToken(): string | null {
  const entry = document.cookie
    .split("; ")
    .find((pair) => pair.startsWith(`${CSRF_COOKIE}=`));
  return entry === undefined ? null : decodeURIComponent(entry.slice(CSRF_COOKIE.length + 1));
}

interface ApiInit {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  /** Sent byte-for-byte with `contentType` — used by the CSV upload (no multipart). */
  raw?: BodyInit;
  contentType?: string;
  /** Extra headers (Phase 6: the sync endpoint's required Idempotency-Key). */
  headers?: Record<string, string>;
  signal?: AbortSignal | undefined;
  /**
   * v9.7.6: per-call deadline override. The 10 s default is the right
   * fail-fast for ordinary pages (a DB outage should surface in seconds, not
   * minutes), but the discovery endpoints legitimately search several free
   * external engines — the backend now bounds those runs to ~8 s and returns
   * partial results, and these calls get a 30 s deadline so a slow-but-
   * working search is never mistaken for a dead API.
   */
  timeoutMs?: number;
  /**
   * A timeout on a long-running discovery call is NOT evidence the backend
   * is gone — marking the whole app "unreachable" off one slow search made
   * every page show an API-failure banner (the owner's report). Defaults to
   * true for ordinary requests; discovery passes false.
   */
  timeoutMarksUnreachable?: boolean;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function parseEnvelope(body: unknown): ApiError {
  if (isRecord(body) && isRecord(body["error"])) {
    const error = body["error"];
    return new ApiError(
      typeof error["code"] === "string" ? error["code"] : "UNKNOWN",
      typeof error["message"] === "string" ? error["message"] : "Request failed",
      0, // status is set by the caller
      typeof error["request_id"] === "string" ? error["request_id"] : "-",
    );
  }
  return new ApiError("UNKNOWN", "Request failed", 0, "-");
}

export async function apiFetch<T>(path: string, init: ApiInit = {}): Promise<T> {
  const method = init.method ?? "GET";
  const headers: Record<string, string> = { ...(init.headers ?? {}) };
  const bearer = storedSessionToken();
  if (bearer !== null) headers["Authorization"] = `Bearer ${bearer}`;
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") {
    const token = csrfToken();
    if (token !== null) headers[CSRF_HEADER] = token;
  }
  // v8.2: every request is bounded. Before, an unreachable database made the
  // API answer in 12-77 s and the UI showed eternal spinners; a browser-side
  // deadline (30 s) turns that into a clear, retryable error. A caller's own
  // signal still wins — the deadline aborts alongside it.
  const timeoutMs = init.timeoutMs ?? REQUEST_TIMEOUT_MS;
  const deadline = AbortSignal.timeout(timeoutMs);
  const signals: AbortSignal[] = init.signal !== undefined ? [init.signal, deadline] : [deadline];
  const requestInit: RequestInit = {
    method,
    headers,
    credentials: "include",
    signal: AbortSignal.any(signals),
  };
  if (init.raw !== undefined) {
    requestInit.body = init.raw;
    headers["Content-Type"] = init.contentType ?? "application/octet-stream";
  } else if (init.body !== undefined) {
    // Some callers pass a pre-stringified body; send strings byte-for-byte
    // instead of double-encoding them (a quoted JSON string would 422 server-side).
    requestInit.body = typeof init.body === "string" ? init.body : JSON.stringify(init.body);
  }
  let response: Response;
  try {
    response = await fetch(API_BASE + path, requestInit);
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    if (error instanceof DOMException && error.name === "TimeoutError") {
      if (init.timeoutMarksUnreachable !== false) markConnectionState("unreachable");
      throw new ApiError(
        "NETWORK_TIMEOUT",
        `The API did not answer within ${String(Math.round(timeoutMs / 1000))} s - retry in a few seconds.`,
        0,
        "-",
      );
    }
    markConnectionState("unreachable");
    throw new ApiError("NETWORK", "Could not reach the API. Is the backend running?", 0, "-");
  }
  const payload: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const apiError = parseEnvelope(payload);
    if (response.status === 503 || apiError.code === "SERVICE_UNAVAILABLE") {
      markConnectionState("degraded");
    } else {
      markConnectionState("ok");
    }
    throw new ApiError(apiError.code, apiError.message, response.status, apiError.requestId);
  }
  markConnectionState("ok");
  return payload as T;
}

// --- Health (Phase 0 contract, unchanged) ---
export async function fetchLive(signal?: AbortSignal): Promise<LiveResponse> {
  const data = await apiFetch<unknown>("/api/v1/health/live", { signal });
  if (!isRecord(data) || data["status"] !== "alive") throw new Error("Unexpected /health/live response");
  return data as unknown as LiveResponse;
}

export async function fetchReady(signal?: AbortSignal): Promise<ReadyResponse> {
  const data = await apiFetch<unknown>("/api/v1/health/ready", { signal });
  if (!isRecord(data) || !isRecord(data["checks"])) throw new Error("Unexpected /health/ready response");
  if (data["status"] !== "ready" && data["status"] !== "not_ready") {
    throw new Error("Unexpected /health/ready status");
  }
  return data as unknown as ReadyResponse;
}

// --- Authentication (Phase 2) ---
export interface RegisterInput {
  email: string;
  password: string;
  organization_name: string;
}

export interface LoginInput {
  email: string;
  password: string;
}

export const authApi = {
  async register(input: RegisterInput): Promise<{ user: UserDto; organization: OrganizationBrief }> {
    const data = await apiFetch<{ user: UserDto; organization: OrganizationBrief; session_token?: string }>(
      "/api/v1/auth/register",
      { method: "POST", body: input },
    );
    saveSessionToken(data["session_token"]);
    return { user: data.user, organization: data.organization };
  },
  async login(input: LoginInput): Promise<{ user: UserDto; organization_id: string | null }> {
    const data = await apiFetch<{
      user: UserDto;
      organization_id: string | null;
      session_token?: string;
    }>("/api/v1/auth/login", { method: "POST", body: input });
    saveSessionToken(data["session_token"]);
    return { user: data.user, organization_id: data.organization_id };
  },
  async logout(): Promise<null> {
    const result = await apiFetch<null>("/api/v1/auth/logout", { method: "POST" });
    clearSessionToken();
    return result;
  },
  async me(signal?: AbortSignal): Promise<MeResponse> {
    return apiFetch<MeResponse>("/api/v1/auth/me", { signal });
  },
  async switchOrganization(organizationId: string): Promise<{ organization: OrganizationBrief }> {
    return apiFetch("/api/v1/auth/switch-organization", {
      method: "POST",
      body: { organization_id: organizationId },
    });
  },
};

// --- Tenant reads (Phase 1 endpoints, now session-authenticated) ---
export const tenantApi = {
  async currentOrganization(signal?: AbortSignal): Promise<Organization> {
    return apiFetch<Organization>("/api/v1/organizations/current", { signal });
  },
  async workspaces(signal?: AbortSignal): Promise<Workspace[]> {
    const data = await apiFetch<unknown[]>("/api/v1/workspaces", { signal });
    return data as Workspace[];
  },
  async createWorkspace(name: string): Promise<WorkspaceCreated> {
    return apiFetch("/api/v1/workspaces", { method: "POST", body: { name } });
  },
  async members(signal?: AbortSignal): Promise<Member[]> {
    const data = await apiFetch<unknown[]>("/api/v1/organizations/members", { signal });
    return data as Member[];
  },
};

// --- Catalogue (Phase 3): categories, products, history ---
export interface CategoryDefinition {
  id: string;
  slug: string;
  display_name: string;
  schema_version: number;
  attributes_schema: {
    required?: string[];
    properties: Record<string, { type: string; label?: string; enum?: unknown[]; nullable?: boolean }>;
  };
  comparison_profile: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface Product {
  id: string;
  category_id: string;
  display_name: string;
  brand: string;
  manufacturer: string | null;
  canonical_model: string | null;
  sku: string | null;
  gtin: string | null;
  canonical_url: string | null;
  attributes: Record<string, unknown>;
  attributes_schema_version: number;
  identity_key: string;
  lifecycle_status: string;
  current_price: string | null;
  current_currency: string | null;
  current_availability: string | null;
  last_observed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ProductPage {
  items: Product[];
  total: number;
  limit: number;
  offset: number;
}

export interface Observation {
  id: string;
  product_id: string;
  listing_id: string | null;
  source_id: string;
  capture_method: string;
  observed_at: string;
  collected_at: string;
  price: string | null;
  currency: string | null;
  availability: string | null;
  attributes_snapshot: Record<string, unknown>;
  source_url: string | null;
  quality_status: string;
}

export interface HistoryPage {
  items: Observation[];
  next_cursor: string | null;
  limit: number;
}

export interface CreateProductInput {
  category_id: string;
  display_name: string;
  brand: string;
  attributes: Record<string, unknown>;
  manufacturer?: string;
  canonical_model?: string;
  sku?: string;
  gtin?: string;
  canonical_url?: string;
}

export interface RecordObservationInput {
  source_id: string;
  capture_method: string;
  price?: string | number;
  currency?: string;
  availability?: string;
  observed_at?: string;
  source_url?: string;
}

export interface Source {
  id: string;
  organization_id: string;
  name: string;
  source_type: string;
  is_customer_owned: boolean;
  created_at: string;
  updated_at: string;
}

export const catalogueApi = {
  async categories(signal?: AbortSignal): Promise<CategoryDefinition[]> {
    const data = await apiFetch<unknown[]>("/api/v1/categories", { signal });
    return data as CategoryDefinition[];
  },
  async createCategory(input: {
    slug: string;
    display_name: string;
    attributes_schema: Record<string, unknown>;
    required: string[];
  }): Promise<CategoryDefinition> {
    return apiFetch("/api/v1/categories", { method: "POST", body: input });
  },
  async sources(signal?: AbortSignal): Promise<Source[]> {
    const data = await apiFetch<unknown[]>("/api/v1/sources", { signal });
    return data as Source[];
  },
  async createSource(input: { name: string; source_type?: string }): Promise<Source> {
    return apiFetch("/api/v1/sources", { method: "POST", body: input });
  },
  async products(
    params: { category_slug?: string; limit?: number; offset?: number } = {},
    signal?: AbortSignal,
  ): Promise<ProductPage> {
    const query = new URLSearchParams();
    if (params.category_slug !== undefined) query.set("category_slug", params.category_slug);
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    if (params.offset !== undefined) query.set("offset", String(params.offset));
    const suffix = query.size > 0 ? `?${query.toString()}` : "";
    return apiFetch<ProductPage>(`/api/v1/products${suffix}`, { signal });
  },
  async product(productId: string, signal?: AbortSignal): Promise<Product> {
    return apiFetch<Product>(`/api/v1/products/${productId}`, { signal });
  },
  async createProduct(input: CreateProductInput): Promise<Product> {
    return apiFetch("/api/v1/products", { method: "POST", body: input });
  },
  async history(
    productId: string,
    params: { limit?: number; before?: string } = {},
    signal?: AbortSignal,
  ): Promise<HistoryPage> {
    const query = new URLSearchParams();
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    if (params.before !== undefined) query.set("before", params.before);
    const suffix = query.size > 0 ? `?${query.toString()}` : "";
    return apiFetch<HistoryPage>(`/api/v1/products/${productId}/history${suffix}`, { signal });
  },
  async recordObservation(productId: string, input: RecordObservationInput): Promise<Observation> {
    return apiFetch(`/api/v1/products/${productId}/observations`, { method: "POST", body: input });
  },
};

/** True when the error means "no valid session" (used by the protected route). */
export function isUnauthorized(error: unknown): boolean {
  return error instanceof ApiError && (error.code === "UNAUTHORIZED" || error.status === 401);
}

// --- Imports (Phase 4): CSV upload → mapping preview → commit → history ---
export interface ImportUploadReport {
  evidence_id: string;
  source_id: string;
  filename: string;
  size_bytes: number;
  checksum_sha256: string;
  columns: string[];
  delimiter: string;
  row_count: number;
  sample_rows: Array<Record<string, string>>;
}

export interface RejectedRow {
  row_index: number;
  reason: string;
}

export interface ImportRowPreview {
  row_index: number;
  display_name: string;
  brand: string;
  external_id: string;
  price: string | null;
  currency: string | null;
  availability: string | null;
}

export interface ImportPreviewReport {
  evidence_id: string;
  category_slug: string;
  columns: string[];
  total_rows: number;
  accepted: number;
  rejected: RejectedRow[];
  samples: ImportRowPreview[];
}

export interface ImportCommitResult {
  status: "committed" | "duplicate";
  run_id: string;
  accepted: number;
  rejected: RejectedRow[];
  product_ids: string[];
  message: string;
}

export interface ImportRun {
  id: string;
  organization_id: string;
  source_id: string;
  run_type: string;
  status: string;
  attempt: number;
  records_seen: number;
  records_accepted: number;
  records_rejected: number;
  error_classification: string | null;
  evidence_id: string | null;
  mapping_fingerprint: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface ImportRunItem {
  id: string;
  run_id: string;
  row_index: number;
  status: string;
  error_code: string | null;
  error_reason: string | null;
  external_id: string | null;
  product_id: string | null;
}

export interface ImportRunDetail {
  run: ImportRun;
  items: ImportRunItem[];
}

export interface ImportPreviewInput {
  evidence_id: string;
  category_slug: string;
  mapping: Record<string, string>;
}

export interface ImportCommitInput extends ImportPreviewInput {
  force_reimport?: boolean;
}

export const importApi = {
  /** Upload one CSV file for a source. Raw bytes, no multipart, no JSON. */
  async upload(
    sourceId: string,
    filename: string,
    content: BodyInit,
    contentType = "text/csv",
  ): Promise<ImportUploadReport> {
    const query = new URLSearchParams({ filename });
    return apiFetch(`/api/v1/sources/${sourceId}/import/upload?${query.toString()}`, {
      method: "POST",
      raw: content,
      contentType,
    });
  },
  async preview(sourceId: string, input: ImportPreviewInput): Promise<ImportPreviewReport> {
    return apiFetch(`/api/v1/sources/${sourceId}/import/preview`, { method: "POST", body: input });
  },
  async commit(sourceId: string, input: ImportCommitInput): Promise<ImportCommitResult> {
    return apiFetch(`/api/v1/sources/${sourceId}/import/commit`, { method: "POST", body: input });
  },
  async runs(sourceId: string | undefined, signal?: AbortSignal): Promise<ImportRun[]> {
    const suffix = sourceId === undefined ? "" : `?source_id=${encodeURIComponent(sourceId)}`;
    const data = await apiFetch<unknown[]>(`/api/v1/imports${suffix}`, { signal });
    return data as ImportRun[];
  },
  async run(
    runId: string,
    params: { item_status?: string } = {},
    signal?: AbortSignal,
  ): Promise<ImportRunDetail> {
    const query = new URLSearchParams();
    if (params.item_status !== undefined) query.set("item_status", params.item_status);
    const suffix = query.size > 0 ? `?${query.toString()}` : "";
    return apiFetch<ImportRunDetail>(`/api/v1/imports/${runId}${suffix}`, { signal });
  },
};

export function isValidationError(error: unknown): boolean {
  return error instanceof ApiError && error.status === 422;
}

// --- Web sources (Phase 6): register → inspect → approve → sync lifecycle ---
export interface WebSourceDetail {
  id: string;
  organization_id: string;
  name: string;
  source_type: string;
  is_customer_owned: boolean;
  status: string;
  source_url: string | null;
  capability_report: Record<string, unknown> | null;
  last_inspected_at: string | null;
  last_sync_at: string | null;
  last_sync_ok_at: string | null;
  last_sync_error_code: string | null;
  last_sync_error_message: string | null;
  sync_failure_streak: number;
  sync_cadence_seconds: number | null;
  next_sync_at: string | null;
  sync_category_slug: string | null;
  created_at: string;
  updated_at: string;
}

export interface WebSourceSample {
  title: string | null;
  price: string | null;
  price_text: string | null;
  currency: string | null;
  availability: string | null;
  url: string | null;
  source: string;
}

/** The honest inspection report (8.2): per-capability [status, detail]. */
export interface CapabilityReport {
  extractor_version: string;
  start_url: string;
  final_url: string;
  title: string | null;
  pages_fetched: number;
  robots: { fetched: boolean; unreachable: boolean; rules: number };
  capabilities: Record<string, [string, string]>;
  samples: WebSourceSample[];
  error?: string;
  message?: string;
}

export interface SyncEnqueued {
  workflow_run_id: string;
  status: string;
  duplicate: boolean;
}

export const webSourcesApi = {
  async register(input: {
    name: string;
    source_url: string;
    is_customer_owned?: boolean;
  }): Promise<WebSourceDetail> {
    return apiFetch("/api/v1/sources/web", { method: "POST", body: input });
  },
  async inspect(sourceId: string): Promise<CapabilityReport> {
    return apiFetch(`/api/v1/sources/${sourceId}/inspect`, { method: "POST" });
  },
  async approve(
    sourceId: string,
    input: { category_slug: string; cadence_seconds?: number | null },
  ): Promise<WebSourceDetail> {
    return apiFetch(`/api/v1/sources/${sourceId}/approve`, { method: "POST", body: input });
  },
  async pause(sourceId: string): Promise<WebSourceDetail> {
    return apiFetch(`/api/v1/sources/${sourceId}/pause`, { method: "POST" });
  },
  async resume(sourceId: string): Promise<WebSourceDetail> {
    return apiFetch(`/api/v1/sources/${sourceId}/resume`, { method: "POST" });
  },
  /** Phase 13 (§9.4): set or clear the collection cadence; null = manual only. */
  async setSchedule(sourceId: string, cadenceSeconds: number | null): Promise<WebSourceDetail> {
    return apiFetch(`/api/v1/sources/${sourceId}/schedule`, {
      method: "PUT",
      body: { cadence_seconds: cadenceSeconds },
    });
  },
  /** Sync now — the Idempotency-Key is REQUIRED (blueprint 14.2). */
  async sync(sourceId: string, idempotencyKey: string): Promise<SyncEnqueued> {
    return apiFetch(`/api/v1/sources/${sourceId}/sync`, {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
    });
  },
  async detail(sourceId: string, signal?: AbortSignal): Promise<WebSourceDetail> {
    return apiFetch(`/api/v1/sources/${sourceId}`, { signal });
  },
};

// --- API sources (Phase 14, §7.4/§7.5): WooCommerce-shaped stores -----------
export interface ApiSourceDetail {
  source: WebSourceDetail;
  webhook_url: string;
  consumer_key_hint: string | null;
  credentials_stored: boolean;
  is_demo_data: boolean;
}

export interface ApiConnectResult {
  source: WebSourceDetail;
  /** The delivery URL the store's webhook admin posts to. */
  webhook_url: string;
  /** Shown EXACTLY ONCE at connect (FR-014); paste into the store's webhook admin. */
  webhook_secret: string;
  consumer_key_hint: string;
}

export interface WebhookReceiptRow {
  id: string;
  provider: string;
  topic: string;
  provider_event_id: string;
  signature_valid: boolean;
  status: string;
  workflow_run_id: string | null;
  received_at: string;
}

export const apiSourcesApi = {
  async connect(input: {
    name: string;
    base_url: string;
    consumer_key: string;
    consumer_secret: string;
  }): Promise<ApiConnectResult> {
    return apiFetch("/api/v1/sources/api", { method: "POST", body: input });
  },
  async inspect(sourceId: string): Promise<Record<string, unknown>> {
    return apiFetch(`/api/v1/sources/api/${sourceId}/inspect`, { method: "POST" });
  },
  async approve(sourceId: string, categorySlug: string): Promise<WebSourceDetail> {
    return apiFetch(`/api/v1/sources/api/${sourceId}/approve`, {
      method: "POST",
      body: { category_slug: categorySlug },
    });
  },
  /** Sync now — the Idempotency-Key is REQUIRED (§14.2, like the web sync). */
  async sync(
    sourceId: string,
    idempotencyKey: string,
  ): Promise<{ workflow_run_id: string; status: string; duplicate: boolean }> {
    return apiFetch(`/api/v1/sources/api/${sourceId}/sync`, {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
    });
  },
  async rotateWebhookSecret(
    sourceId: string,
  ): Promise<{ webhook_secret: string; webhook_url: string }> {
    return apiFetch(`/api/v1/sources/api/${sourceId}/rotate-webhook-secret`, { method: "POST" });
  },
  async detail(sourceId: string, signal?: AbortSignal): Promise<ApiSourceDetail> {
    return apiFetch(`/api/v1/sources/api/${sourceId}`, { signal });
  },
  async receipts(sourceId: string, signal?: AbortSignal): Promise<WebhookReceiptRow[]> {
    return apiFetch(`/api/v1/sources/api/${sourceId}/webhook-events`, { signal });
  },
  async disconnect(sourceId: string): Promise<void> {
    await apiFetch(`/api/v1/sources/api/${sourceId}`, { method: "DELETE" });
  },
};

// --- Competitors (Phase 7): records, discovery, verification, approval ------
export interface Competitor {
  id: string;
  organization_id: string;
  name: string;
  canonical_url: string | null;
  market: string | null;
  notes: string | null;
  lifecycle: string; // candidate | verified | approved | monitored | paused | rejected
  classification: string; // direct | adjacent | potential | irrelevant
  origin: string; // manual | discovery
  verification: Record<string, unknown> | null;
  verified_at: string | null;
  decided_at: string | null;
  discovered_at: string | null;
  discovery_request_id: string | null;
  discovery_evidence: Record<string, unknown> | null;
  unresolved_questions: string[] | null;
  created_at: string;
  updated_at: string;
}

export interface CompetitorCoverage {
  id: string;
  competitor_id: string;
  category_slug: string;
  status: string; // verified | not_verified | unknown
  confidence: string | null;
  evidence: Record<string, unknown> | null;
  verified_at: string | null;
}

export interface CompetitorProfile {
  competitor: Competitor;
  coverage: CompetitorCoverage[];
  source: WebSourceDetail | null;
}

export interface DiscoveryRequest {
  id: string;
  organization_id: string;
  entry_path: string; // guided | question
  market: string | null;
  business_type: string | null;
  category_slugs: string[];
  query: string | null;
  status: string; // requested | searching | candidates_found | verifying | owner_review | completed
  provider: string | null;
  error_code: string | null;
  error_message: string | null;
  candidates_found: number;
  created_at: string;
  updated_at: string;
}

export interface DiscoveryOutcome {
  request: DiscoveryRequest;
  candidates: Competitor[];
}

export const competitorsApi = {
  async list(
    params: { lifecycle?: string; search?: string } = {},
    signal?: AbortSignal,
  ): Promise<Competitor[]> {
    const search = new URLSearchParams();
    if (params.lifecycle) search.set("lifecycle", params.lifecycle);
    if (params.search) search.set("search", params.search);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiFetch(`/api/v1/competitors${suffix}`, { signal });
  },
  async add(input: {
    name: string;
    canonical_url?: string | null;
    market?: string | null;
    notes?: string | null;
    classification?: string;
  }): Promise<Competitor> {
    return apiFetch("/api/v1/competitors", { method: "POST", body: input });
  },
  async update(
    competitorId: string,
    input: { name?: string; market?: string | null; notes?: string | null; classification?: string },
  ): Promise<Competitor> {
    return apiFetch(`/api/v1/competitors/${competitorId}`, { method: "PATCH", body: input });
  },
  async verify(competitorId: string): Promise<Competitor> {
    return apiFetch(`/api/v1/competitors/${competitorId}/verify`, { method: "POST" });
  },
  async approve(
    competitorId: string,
    input: {
      classification?: string | null;
      start_monitoring?: boolean;
      monitored_category_slug?: string | null;
      cadence_seconds?: number | null;
    },
  ): Promise<Competitor> {
    return apiFetch(`/api/v1/competitors/${competitorId}/approve`, { method: "POST", body: input });
  },
  async reject(competitorId: string): Promise<Competitor> {
    return apiFetch(`/api/v1/competitors/${competitorId}/reject`, { method: "POST" });
  },
  async pause(competitorId: string): Promise<Competitor> {
    return apiFetch(`/api/v1/competitors/${competitorId}/pause`, { method: "POST" });
  },
  async resume(competitorId: string): Promise<Competitor> {
    return apiFetch(`/api/v1/competitors/${competitorId}/resume`, { method: "POST" });
  },
  async remove(competitorId: string): Promise<void> {
    return apiFetch(`/api/v1/competitors/${competitorId}`, { method: "DELETE" });
  },
  async setCoverage(
    competitorId: string,
    input: {
      category_slug: string;
      status: string;
      confidence?: string | null;
      evidence?: Record<string, unknown> | null;
    },
  ): Promise<CompetitorCoverage[]> {
    return apiFetch(`/api/v1/competitors/${competitorId}/coverage`, { method: "PUT", body: input });
  },
  async updateSchedule(
    competitorId: string,
    cadence_seconds: number | null,
  ): Promise<Competitor> {
    return apiFetch(`/api/v1/competitors/${competitorId}/schedule`, {
      method: "POST",
      body: { cadence_seconds },
    });
  },
  async profile(competitorId: string, signal?: AbortSignal): Promise<CompetitorProfile> {
    return apiFetch(`/api/v1/competitors/${competitorId}`, { signal });
  },
};

export const discoveryApi = {
  /** One bounded discovery run: candidates land unmonitored in owner_review. */
  async request(input: {
    entry_path: "guided" | "question";
    market?: string | null;
    business_type?: string | null;
    category_slugs?: string[];
    query?: string | null;
  }): Promise<DiscoveryOutcome> {
    return apiFetch("/api/v1/discovery/requests", {
      method: "POST",
      body: input,
      timeoutMs: DISCOVERY_TIMEOUT_MS,
      timeoutMarksUnreachable: false,
    });
  },
  async get(requestId: string, signal?: AbortSignal): Promise<DiscoveryOutcome> {
    return apiFetch(`/api/v1/discovery/requests/${requestId}`, {
      signal,
      timeoutMs: DISCOVERY_TIMEOUT_MS,
      timeoutMarksUnreachable: false,
    });
  },
};

// --- Matching + price intelligence (Phase 8): matches, queue, price math ----
export interface MatchRow {
  id: string;
  listing_id: string;
  product_id: string;
  match_type: string; // exact | probable | ambiguous
  status: string; // confirmed | pending | rejected
  score: string; // Decimal-as-string (0..1)
  method: string; // identifier | identity | rules
  matched_fields: string[];
  conflicts: string[];
  detail: Record<string, unknown>;
  category_slug: string;
  schema_version: number;
  proposed_at: string;
  reviewer_id: string | null;
  reviewed_at: string | null;
}

export interface ReviewQueueItem {
  match: MatchRow;
  listing_title: string;
  product_name: string;
}

export interface MatchProposal {
  listing_id: string;
  candidates_considered: number;
  confirmed: MatchRow | null;
  pending: number;
  unmatched: number;
}

export interface BucketStats {
  currency: string;
  variant_key: string;
  minimum: string;
  median: string;
  maximum: string;
  sample_count: number;
  last_observed_at: string | null;
  sources: string[];
}

export interface PricePosition {
  comparable: boolean;
  not_comparable_reason: string | null;
  customer_price: string | null;
  currency: string | null;
  range_minimum: string | null;
  range_median: string | null;
  range_maximum: string | null;
  absolute_to_median: string | null;
  percent_to_median: string | null;
}

export interface ComparableSet {
  product_id: string;
  buckets: BucketStats[];
  position: PricePosition;
  customer_points: number;
  competitor_points: number;
}

export interface PricePointRow {
  observation_id: string;
  listing_id: string | null;
  source_id: string;
  source_name: string | null;
  price: string;
  currency: string;
  observed_at: string;
  variant_key: string;
  source_url: string | null;
}

export interface PriceChangeRow {
  before: string;
  after: string;
  currency: string;
  variant_key: string;
  absolute_delta: string;
  percent_delta: string | null;
  detected_at: string;
  before_observation_id: string;
  after_observation_id: string;
  source_id: string;
  confidence: string;
  extractor_version: string | null;
  source_url: string | null;
}

export interface HistoryResponse {
  product_id: string;
  currency: string;
  variant_key: string;
  bucket: BucketStats | null;
  customer_series: PricePointRow[];
  competitor_series: PricePointRow[];
  changes: PriceChangeRow[];
  movement: {
    before?: string | null;
    after?: string | null;
    absolute?: string | null;
    percent?: string | null;
    from_time?: string | null;
    to_time?: string | null;
    currency?: string | null;
    variant_key?: string | null;
    reason?: string | null;
  };
  note?: string | null;
}

export interface SummaryRow {
  product_id: string;
  product_name: string;
  category_slug: string;
  position: PricePosition;
  buckets: BucketStats[];
  match_count: number;
  match_confidence: string | null;
}

export const matchingApi = {
  async propose(listingId: string): Promise<MatchProposal> {
    return apiFetch(`/api/v1/listings/${listingId}/propose-match`, { method: "POST" });
  },
  async reviewQueue(signal?: AbortSignal): Promise<ReviewQueueItem[]> {
    return apiFetch("/api/v1/matches/review-queue", { signal });
  },
  async list(params: { status?: string; product_id?: string } = {}, signal?: AbortSignal): Promise<MatchRow[]> {
    const search = new URLSearchParams();
    if (params.status) search.set("status", params.status);
    if (params.product_id) search.set("product_id", params.product_id);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiFetch(`/api/v1/matches${suffix}`, { signal });
  },
  async confirm(matchId: string): Promise<MatchRow> {
    return apiFetch(`/api/v1/matches/${matchId}/confirm`, { method: "POST" });
  },
  async reject(matchId: string): Promise<MatchRow> {
    return apiFetch(`/api/v1/matches/${matchId}/reject`, { method: "POST" });
  },
};

export const priceApi = {
  async comparableSet(productId: string, signal?: AbortSignal): Promise<ComparableSet> {
    return apiFetch(`/api/v1/products/${productId}/price-intelligence`, { signal });
  },
  /** currency is REQUIRED server-side: a mixed series is impossible (13.4). */
  async history(
    productId: string,
    params: { currency: string; variant_key?: string },
    signal?: AbortSignal,
  ): Promise<HistoryResponse> {
    const search = new URLSearchParams({ currency: params.currency });
    if (params.variant_key) search.set("variant_key", params.variant_key);
    return apiFetch(`/api/v1/products/${productId}/price-history?${search.toString()}`, { signal });
  },
  async summary(
    params: { product_id?: string } = {},
    signal?: AbortSignal,
  ): Promise<SummaryRow[]> {
    const search = new URLSearchParams();
    if (params.product_id) search.set("product_id", params.product_id);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiFetch(`/api/v1/price-intelligence${suffix}`, { signal });
  },
};

// --- Notifications + alerts (Phase 9): center, rules, preferences, delivery --
export interface AlertRow {
  id: string;
  rule_type: string;
  severity: string; // info | low | medium | high | critical
  entity_type: string;
  entity_id: string | null;
  title: string;
  summary: string;
  evidence: Record<string, unknown>;
  dedupe_key: string;
  status: string; // unread | read | acknowledged | resolved
  created_at: string;
  read_at: string | null;
  acknowledged_at: string | null;
  resolved_at: string | null;
}

export interface AlertRuleRow {
  id: string;
  rule_type: string;
  severity: string;
  threshold_pct: string | null;
  cooldown_minutes: number;
  enabled: boolean;
}

export interface PrefsRow {
  email_enabled: boolean;
  quiet_start: string | null;
  quiet_end: string | null;
  minimum_severity: string;
  muted_rule_types: string[];
}

export interface EvaluateOutcome {
  product_id: string;
  created: number;
  suppressed: number;
  digest_overflow: number;
  changes_seen: number;
}

export interface DrainOutcome {
  sent: number;
  skipped: number;
  failed: number;
  pending_seen: number;
}

export const notificationsApi = {
  async list(
    params: { status?: string; rule_type?: string } = {},
    signal?: AbortSignal,
  ): Promise<AlertRow[]> {
    const search = new URLSearchParams();
    if (params.status) search.set("status", params.status);
    if (params.rule_type) search.set("rule_type", params.rule_type);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiFetch(`/api/v1/notifications${suffix}`, { signal });
  },
  async unreadCount(signal?: AbortSignal): Promise<{ unread: number }> {
    return apiFetch("/api/v1/notifications/unread-count", { signal });
  },
  async markRead(alertId: string): Promise<AlertRow> {
    return apiFetch(`/api/v1/notifications/${alertId}/read`, { method: "POST" });
  },
  async acknowledge(alertId: string): Promise<AlertRow> {
    return apiFetch(`/api/v1/notifications/${alertId}/acknowledge`, { method: "POST" });
  },
  async resolve(alertId: string): Promise<AlertRow> {
    return apiFetch(`/api/v1/notifications/${alertId}/resolve`, { method: "POST" });
  },
  async rules(signal?: AbortSignal): Promise<AlertRuleRow[]> {
    return apiFetch("/api/v1/alert-rules", { signal });
  },
  async updateRule(
    ruleId: string,
    changes: { severity?: string; threshold_pct?: string; cooldown_minutes?: number; enabled?: boolean },
  ): Promise<AlertRuleRow> {
    return apiFetch(`/api/v1/alert-rules/${ruleId}`, { method: "PATCH", body: JSON.stringify(changes) });
  },
  async preferences(signal?: AbortSignal): Promise<PrefsRow> {
    return apiFetch("/api/v1/notification-preferences", { signal });
  },
  async updatePreferences(changes: {
    email_enabled?: boolean;
    quiet_start?: string | null;
    quiet_end?: string | null;
    minimum_severity?: string;
    muted_rule_types?: string[];
  }): Promise<PrefsRow> {
    return apiFetch("/api/v1/notification-preferences", { method: "PUT", body: JSON.stringify(changes) });
  },
  async deliverPending(): Promise<DrainOutcome> {
    return apiFetch("/api/v1/alerts/deliver-pending", { method: "POST" });
  },
};

// --- Global trends + customer voice (Phase 10): external evidence, labelled --
export interface TrendRow {
  id: string;
  topic: string;
  geography: string;
  period_start: string;
  period_end: string;
  source_name: string;
  source_url: string | null;
  measure: string;
  unit: string; // relative_0_100 — the anti-masquerade field
  value: string;
  methodology: string;
  limitations: string;
  sample_metadata: Record<string, unknown> | null;
  is_small_sample: boolean;
  collected_at: string;
}

export interface ThemeRow {
  id: string;
  theme: string;
  stance: string; // positive | negative | mixed | neutral
  sample_size: number;
  method: string;
  extractor_version: number;
  evidence_item_ids: string[];
  confidence: string;
  is_small_sample: boolean;
  limitations: string;
  product_id: string | null;
  category_slug: string | null;
}

export interface FeedbackItemRow {
  id: string;
  external_ref: string;
  source_name: string;
  source_url: string | null;
  published_at: string;
  permission_basis: string;
  reuse_permitted: boolean;
  text_included: boolean;
  text: string | null;
  product_id: string | null;
  category_slug: string | null;
}

export interface IngestOutcome {
  created: number;
  duplicates: number;
  rejected: number;
}

export interface TrendIngestItem {
  topic: string;
  geography: string;
  period_start: string;
  period_end: string;
  source_name: string;
  source_url?: string | null;
  measure: string;
  unit: string;
  value: string;
  methodology: string;
  limitations: string;
  sample_metadata?: Record<string, unknown> | null;
}

export interface FeedbackIngestItem {
  source_name: string;
  source_url?: string | null;
  external_ref: string;
  published_at: string;
  text: string;
  permission_basis: string;
  reuse_permitted?: boolean;
  product_id?: string | null;
  category_slug?: string | null;
}

// --- v8.2 external discovery contracts (previews; nothing persists) ---
export interface DiscoverProvenance {
  served_by: string | null;
  attempted: string[];
  notes: string[];
  degraded: boolean;
  note: string | null;
}

export interface DiscoverTrendsResponse {
  payloads: TrendIngestItem[];
  honesty_label: string;
  provenance: DiscoverProvenance;
}

export interface DiscoverFeedbackResponse {
  payloads: FeedbackIngestItem[];
  provenance: DiscoverProvenance;
}

export const trendsApi = {
  async list(
    params: { topic?: string; geography?: string } = {},
    signal?: AbortSignal,
  ): Promise<TrendRow[]> {
    const search = new URLSearchParams();
    if (params.topic) search.set("topic", params.topic);
    if (params.geography) search.set("geography", params.geography);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiFetch(`/api/v1/trends${suffix}`, { signal });
  },
  async label(signal?: AbortSignal): Promise<{ label: string }> {
    return apiFetch("/api/v1/trends/label", { signal });
  },
  async ingest(signals: TrendIngestItem[]): Promise<IngestOutcome> {
    return apiFetch("/api/v1/trends/ingest", {
      method: "POST",
      body: JSON.stringify({ signals }),
    });
  },
  /** v8.2: search FREE news APIs for coverage-volume trend payloads (previews). */
  async discover(
    query: string,
    geography: string = "US",
    signal?: AbortSignal,
  ): Promise<DiscoverTrendsResponse> {
    return apiFetch("/api/v1/trends/discover", {
      method: "POST",
      body: JSON.stringify({ query, geography, limit: 10 }),
      signal,
      timeoutMs: DISCOVERY_TIMEOUT_MS,
      timeoutMarksUnreachable: false,
    });
  },
  /** v9.2: remove one saved trend signal (owner/admin). */
  async remove(id: string): Promise<void> {
    await apiFetch(`/api/v1/trends/${encodeURIComponent(id)}`, { method: "DELETE" });
  },
};

export const feedbackApi = {
  async themes(
    params: { category_slug?: string } = {},
    signal?: AbortSignal,
  ): Promise<ThemeRow[]> {
    const search = new URLSearchParams();
    if (params.category_slug) search.set("category_slug", params.category_slug);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiFetch(`/api/v1/feedback/themes${suffix}`, { signal });
  },
  async items(
    params: { category_slug?: string } = {},
    signal?: AbortSignal,
  ): Promise<FeedbackItemRow[]> {
    const search = new URLSearchParams();
    if (params.category_slug) search.set("category_slug", params.category_slug);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiFetch(`/api/v1/feedback/items${suffix}`, { signal });
  },
  async ingest(items: FeedbackIngestItem[]): Promise<IngestOutcome> {
    return apiFetch("/api/v1/feedback/ingest", {
      method: "POST",
      body: JSON.stringify({ items }),
    });
  },
  async regenerateThemes(categorySlug: string): Promise<{ themes: number; items_considered: number; extractor_version: number }> {
    return apiFetch("/api/v1/feedback/themes/regenerate", {
      method: "POST",
      body: JSON.stringify({ category_slug: categorySlug }),
    });
  },
  /** v8.2: search FREE public forums for complaint previews. */
  async discover(
    query: string,
    signal?: AbortSignal,
    categorySlug?: string,
  ): Promise<DiscoverFeedbackResponse> {
    return apiFetch("/api/v1/feedback/discover", {
      method: "POST",
      body: JSON.stringify({
        query,
        limit: 10,
        // v9.8: stamp the page's category scope so saved evidence satisfies
        // the ingest association rule (product OR category).
        ...(categorySlug ? { category_slug: categorySlug } : {}),
      }),
      signal,
      timeoutMs: DISCOVERY_TIMEOUT_MS,
      timeoutMarksUnreachable: false,
    });
  },
  /** v9.2: remove one customer-voice item (owner/admin). */
  async remove(id: string): Promise<void> {
    await apiFetch(`/api/v1/feedback/items/${encodeURIComponent(id)}`, { method: "DELETE" });
  },
};

// --- Opportunity engine (Phase 11): reproducible scores, separate confidence --
export interface FactorRow {
  key: string;
  value: number;
  weight: number;
  available: boolean;
  missing_reason: string | null;
  input_summary: string;
}

export interface OpportunityRow {
  id: string;
  category_slug: string;
  display_name: string;
  score: number;
  confidence: number;
  status: string;
  score_version: number;
  factor_breakdown: FactorRow[];
  why: string;
  assumptions: string;
  limitations: string;
  validate_next: string;
  owner_notes: string | null;
  created_at: string;
  updated_at: string;
}

export interface EvidenceRow {
  id: string;
  kind: string; // supporting | contradicting
  source_type: string;
  ref: Record<string, unknown>;
  summary: string;
}

export interface RefreshOutcome {
  generated: number;
  updated: number;
  preserved: number;
  skipped_rejected: number;
  score_version: number;
}

export interface OpportunitySettings {
  weights: Record<string, number>;
  fit_categories: Array<{ slug: string; display_name?: string; fit: number }>;
  location: string | null;
  customer_segment: string | null;
  updated_at: string;
}

export const opportunitiesApi = {
  async list(
    params: { status?: string; category_slug?: string } = {},
    signal?: AbortSignal,
  ): Promise<OpportunityRow[]> {
    const search = new URLSearchParams();
    if (params.status) search.set("status", params.status);
    if (params.category_slug) search.set("category_slug", params.category_slug);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiFetch(`/api/v1/opportunities${suffix}`, { signal });
  },
  async get(id: string, signal?: AbortSignal): Promise<OpportunityRow> {
    return apiFetch(`/api/v1/opportunities/${id}`, { signal });
  },
  async evidence(id: string, signal?: AbortSignal): Promise<EvidenceRow[]> {
    return apiFetch(`/api/v1/opportunities/${id}/evidence`, { signal });
  },
  async refresh(): Promise<RefreshOutcome> {
    return apiFetch("/api/v1/opportunities/refresh", { method: "POST" });
  },
  async setStatus(id: string, status: string, ownerNotes?: string): Promise<OpportunityRow> {
    return apiFetch(`/api/v1/opportunities/${id}/status`, {
      method: "PATCH",
      body: JSON.stringify({ status, owner_notes: ownerNotes ?? null }),
    });
  },
  async settings(signal?: AbortSignal): Promise<OpportunitySettings> {
    return apiFetch("/api/v1/opportunities/settings", { signal });
  },
  async updateSettings(body: {
    weights: Record<string, number>;
    fit_categories: Array<{ slug: string; display_name?: string; fit: number }>;
    location?: string | null;
    customer_segment?: string | null;
  }): Promise<OpportunitySettings> {
    return apiFetch("/api/v1/opportunities/settings", {
      method: "PATCH",
      body: JSON.stringify(body),
    });
  },
  async limitations(signal?: AbortSignal): Promise<{ limitations: string }> {
    return apiFetch("/api/v1/opportunities/limitations", { signal });
  },
};

// --- AI Analyst (Phase 12): cited, grounded answers with guardrails -----------
export interface AnalystCitation {
  entity_type: string;
  entity_id: string;
  label: string;
  url: string | null;
  observed_at: string | null;
}

export interface AnalystMessage {
  id: string;
  conversation_id: string;
  role: string;
  content: string;
  run_id: string | null;
  citations: AnalystCitation[];
  abstention: string | null;
  created_at: string | null;
}

export interface AnalystRun {
  id: string;
  conversation_id: string;
  provider: string;
  model: string;
  prompt_version: string;
  status: string;
  question: string;
  answer_text: string | null;
  abstention: string | null;
  citations: AnalystCitation[];
  tool_calls: Array<{ name: string; latency_ms: number; ok: boolean; rows: number | null; error: string | null }>;
  token_usage: Record<string, number> | null;
  latency_ms: number | null;
  error_code: string | null;
  created_at: string;
}

export interface AnalystConversation {
  id: string;
  title: string;
  user_id: string;
  created_at: string;
  updated_at: string;
}

export interface WorkspaceMemory {
  key: string;
  content: string;
  provenance: string;
  updated_at: string;
}

/**
 * §13.8 streaming: the SAME grounded pipeline persists first on the server;
 * v9.7.4 it now runs INSIDE the stream, so every REAL tool call arrives as a
 * ``progress`` event while it executes, then the validated answer streams as
 * paced ``delta`` events and ``done`` closes with the full persisted message
 * + run. HTTP errors (401/403/404/422/429) still surface before the stream
 * opens; a failure DURING the pipeline arrives as an ``error`` event.
 */
export interface AnalystProgressEvent {
  phase: "tool_start" | "tool_end";
  tool: string;
  label: string;
  ok?: boolean;
  rows?: number | null;
}

export interface AnalystStreamEventHandlers {
  onStart(): void;
  onDelta(text: string): void;
  onProgress?(event: AnalystProgressEvent): void;
  onDone(payload: { message: AnalystMessage; run: AnalystRun }): void;
}

function parseSseData(lines: string[]): unknown {
  if (lines.length === 0) return null;
  try {
    return JSON.parse(lines.join("\n"));
  } catch {
    return null;
  }
}

export const analystApi = {
  async createConversation(title?: string): Promise<AnalystConversation> {
    return apiFetch("/api/v1/analyst/conversations", {
      method: "POST",
      body: JSON.stringify({ title: title ?? null }),
    });
  },
  async conversations(signal?: AbortSignal): Promise<AnalystConversation[]> {
    return apiFetch("/api/v1/analyst/conversations", { signal });
  },
  async detail(id: string, signal?: AbortSignal): Promise<{ conversation: AnalystConversation; messages: AnalystMessage[] }> {
    return apiFetch(`/api/v1/analyst/conversations/${id}`, { signal });
  },
  async ask(id: string, question: string): Promise<{ message: AnalystMessage; run: AnalystRun }> {
    return apiFetch(`/api/v1/analyst/conversations/${id}/messages`, {
      method: "POST",
      body: JSON.stringify({ question }),
    });
  },
  /** §13.8: the persisted answer presented over SSE; throws ApiError before the stream opens on any HTTP failure. */
  async streamAsk(id: string, question: string, handlers: AnalystStreamEventHandlers): Promise<void> {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    };
    const bearer = storedSessionToken();
    if (bearer !== null) headers["Authorization"] = `Bearer ${bearer}`;
    const token = csrfToken();
    if (token !== null) headers[CSRF_HEADER] = token;
    let response: Response;
    try {
      response = await fetch(`${API_BASE}/api/v1/analyst/conversations/${id}/messages/stream`, {
        method: "POST",
        headers,
        credentials: "include",
        body: JSON.stringify({ question }),
      });
    } catch {
      throw new ApiError("NETWORK", "Could not reach the API. Is the backend running?", 0, "-");
    }
    if (!response.ok) {
      const payload: unknown = await response.json().catch(() => null);
      const apiError = parseEnvelope(payload);
      throw new ApiError(apiError.code, apiError.message, response.status, apiError.requestId);
    }
    if (response.body === null) {
      throw new ApiError("NETWORK", "Streaming is not supported in this browser.", 0, "-");
    }
    handlers.onStart();
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let boundary = buffer.indexOf("\n\n");
      while (boundary !== -1) {
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        let event = "message";
        const dataLines: string[] = [];
        for (const line of block.split("\n")) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
        }
        if (event === "start") {
          handlers.onStart();
        } else if (event === "progress") {
          const progress = parseSseData(dataLines) as AnalystProgressEvent | null;
          if (progress !== null && typeof progress.tool === "string") {
            handlers.onProgress?.(progress);
          }
        } else if (event === "delta") {
          const delta = parseSseData(dataLines) as { text: string } | null;
          if (delta !== null && typeof delta.text === "string") handlers.onDelta(delta.text);
        } else if (event === "error") {
          const failed = parseSseData(dataLines) as { message?: string } | null;
          throw new ApiError(
            "ANALYST_STREAM_FAILED",
            failed?.message ?? "The analyst failed unexpectedly. Please try again.",
            500,
            "-",
          );
        } else if (event === "done") {
          const done = parseSseData(dataLines) as { message: AnalystMessage; run: AnalystRun } | null;
          if (done !== null) handlers.onDone(done);
        }
        boundary = buffer.indexOf("\n\n");
      }
    }
  },
  async runs(limit = 50, signal?: AbortSignal): Promise<AnalystRun[]> {
    const query = new URLSearchParams({ limit: String(limit) });
    return apiFetch(`/api/v1/analyst/runs?${query.toString()}`, { signal });
  },
  async run(runId: string, signal?: AbortSignal): Promise<AnalystRun> {
    return apiFetch(`/api/v1/analyst/runs/${runId}`, { signal });
  },
  async memories(signal?: AbortSignal): Promise<WorkspaceMemory[]> {
    return apiFetch("/api/v1/analyst/memories", { signal });
  },
  async setMemory(key: string, content: string): Promise<WorkspaceMemory> {
    return apiFetch("/api/v1/analyst/memories", {
      method: "PATCH",
      body: JSON.stringify({ key, content }),
    });
  },
  async forgetMemory(key: string): Promise<{ status: string; key: string }> {
    return apiFetch(`/api/v1/analyst/memories/${encodeURIComponent(key)}`, { method: "DELETE" });
  },
  /** v9.2: remove one conversation and its whole thread (owner/admin). */
  async deleteConversation(id: string): Promise<void> {
    await apiFetch(`/api/v1/analyst/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });
  },
  async capabilities(signal?: AbortSignal): Promise<{
    agent_kind: string;
    /** v9.5: explicit mode on the wire — "llm" | "deterministic". */
    mode?: "llm" | "deterministic";
    provider: string;
    model: string;
    prompt_version: string;
    limitations: string;
  }> {
    return apiFetch("/api/v1/analyst/capabilities", { signal });
  },
};

// --- Reports (Phase 13, FR-085): evidence-backed drafts with exports ----------
export interface ReportSectionRow {
  [field: string]: string | number | null;
}

export interface ReportSection {
  title: string;
  rows: ReportSectionRow[];
  notes?: string | null;
}

export interface ReportCitation {
  entity_type: string;
  entity_id: string;
  label: string;
  url?: string | null;
  observed_at: string | null;
}

export interface ReportRow {
  id: string;
  kind: string;
  title: string;
  status: string;
  params: Record<string, string>;
  sections: ReportSection[];
  citations: ReportCitation[];
  limitations: string;
  report_version: number;
  generated_at: string;
  generation_ms: number | null;
  created?: boolean;
}

export const reportsApi = {
  async generate(kind: string, title: string, params: Record<string, string> = {}, idempotencyKey?: string): Promise<ReportRow> {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
    return apiFetch("/api/v1/reports", {
      method: "POST",
      headers,
      body: JSON.stringify({ kind, title, params }),
    });
  },
  async list(params: { kind?: string } = {}, signal?: AbortSignal): Promise<ReportRow[]> {
    const search = new URLSearchParams();
    if (params.kind) search.set("kind", params.kind);
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiFetch(`/api/v1/reports${suffix}`, { signal });
  },
  async get(id: string, signal?: AbortSignal): Promise<ReportRow> {
    return apiFetch(`/api/v1/reports/${id}`, { signal });
  },
  exportUrl(id: string, format: "markdown" | "csv"): string {
    return `/api/v1/reports/${id}/export?format=${format}`;
  },
  async remove(id: string): Promise<void> {
    await apiFetch(`/api/v1/reports/${id}`, { method: "DELETE" });
  },
};

// --- Monitoring center (Phase 13, §13.9): ops overview, usage, runs, audit ----
export interface OpsLease {
  name: string;
  owner: string;
  lease_until: string;
  fresh: boolean;
}

export interface OpsOverview {
  generated_at: string;
  pending_outbox: number;
  failed_outbox: number;
  runs_by_status: Record<string, number>;
  due_sources: number;
  sources_total: number;
  sources_never_synced: number;
  sources_failing: number;
  sources_stale: number;
  leases: OpsLease[];
}

export interface UsageSummary {
  generated_at: string;
  agent_runs_today: number;
  workflow_runs_today: number;
  web_collections_today: number;
  reports_today: number;
  analyst_daily_quota: number | null;
  analyst_quota_remaining: number | null;
}

export interface WorkflowRunRow {
  id: string;
  run_kind: string;
  status: string;
  attempts: number;
  max_attempts: number;
  error_code: string | null;
  error_message: string | null;
  queued_at: string;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface WorkflowStepRow {
  step_index: number;
  step_name: string;
  status: string;
  attempts: number;
  error_code: string | null;
  error_message: string | null;
}

export interface AuditEventRow {
  id: string;
  actor_user_id: string | null;
  action: string;
  entity_type: string;
  entity_id: string;
  occurred_at: string;
}

export interface HealthCheckRow {
  id: string;
  status: "ok" | "warn" | "fail";
  title: string;
  /** Plain language: what this row watches and what its current state means. */
  what_it_means: string;
  /** Plain language: the next step when this row is warn/fail. */
  what_to_do: string;
  detail: string;
}

export interface AgentStats {
  runs: number;
  succeeded: number;
  failed: number;
  /** Runs that correctly answered "I cannot prove this" (a guardrail success). */
  abstained: number;
  avg_latency_ms: number | null;
  tokens: number;
}

export interface HealthReport {
  generated_at: string;
  checks: HealthCheckRow[];
  agent: AgentStats;
}

/** One research provider's live outcome history (final directive §8.3). */
export interface ProviderHealthRow {
  provider: string;
  kinds: string[];
  attempts: number;
  successes: number;
  failures: number;
  skips: number;
  success_rate: number | null;
  state: "ok" | "degraded" | "failing" | "unknown";
  last_success_at: string | null;
  last_failure_at: string | null;
  last_error_category: string | null;
  last_error_detail: string | null;
  last_items_kept: number;
}

export interface ProviderHealth {
  generated_at: string;
  providers: ProviderHealthRow[];
  note: string;
}

/** Business Overview dashboard (final directive §9.6). */
export interface OverviewMetric {
  key: string;
  label: string;
  value: number;
  detail: string;
}

export interface OverviewFreshnessRow {
  surface: string;
  rows: number;
  last_collected_at: string | null;
  freshness: "fresh" | "aging" | "stale" | "empty";
}

export interface OverviewTopOpportunity {
  id: string;
  category_slug: string;
  score: number;
  confidence: string;
  status: string;
}

export interface BusinessOverview {
  generated_at: string;
  metrics: OverviewMetric[];
  competitor_states: Record<string, number>;
  alerts_by_severity: Record<string, number>;
  unread_alerts: number;
  freshness: OverviewFreshnessRow[];
  top_opportunities: OverviewTopOpportunity[];
  note: string;
}

export const overviewApi = {
  async business(signal?: AbortSignal): Promise<BusinessOverview> {
    return apiFetch("/api/v1/overview", { signal });
  },
};

export const opsApi = {
  async overview(signal?: AbortSignal): Promise<OpsOverview> {
    return apiFetch("/api/v1/ops/overview", { signal });
  },
  /** v7: plain-language system status — what is broken, why, and what to do. */
  async healthReport(signal?: AbortSignal): Promise<HealthReport> {
    return apiFetch("/api/v1/ops/health-report", { signal });
  },
  /** §8.3: which research providers are alive, degraded, or failing — and why. */
  async providerHealth(signal?: AbortSignal): Promise<ProviderHealth> {
    return apiFetch("/api/v1/ops/provider-health", { signal });
  },
};

export const usageApi = {
  async summary(signal?: AbortSignal): Promise<UsageSummary> {
    return apiFetch("/api/v1/usage/summary", { signal });
  },
};

export const workflowApi = {
  async list(
    params: { status?: string | undefined; limit?: number } = {},
    signal?: AbortSignal,
  ): Promise<WorkflowRunRow[]> {
    const search = new URLSearchParams();
    if (params.status) search.set("status", params.status);
    if (params.limit) search.set("limit", String(params.limit));
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiFetch(`/api/v1/workflows${suffix}`, { signal });
  },
  async detail(id: string, signal?: AbortSignal): Promise<{ run: WorkflowRunRow; steps: WorkflowStepRow[] }> {
    return apiFetch(`/api/v1/workflows/${id}`, { signal });
  },
  async replay(id: string): Promise<{ workflow_run_id: string; status: string; duplicate: boolean }> {
    return apiFetch(`/api/v1/workflows/${id}/replay`, { method: "POST" });
  },
};

export const auditApi = {
  async list(
    params: { action_prefix?: string | undefined; limit?: number } = {},
    signal?: AbortSignal,
  ): Promise<AuditEventRow[]> {
    const search = new URLSearchParams();
    if (params.action_prefix) search.set("action_prefix", params.action_prefix);
    if (params.limit) search.set("limit", String(params.limit));
    const suffix = search.toString() ? `?${search.toString()}` : "";
    return apiFetch(`/api/v1/audit-events${suffix}`, { signal });
  },
};
import { DISCOVERY_TIMEOUT_MS, REQUEST_TIMEOUT_MS, markConnectionState } from "./connection";


// --- v9.5: page-level AI summaries (POST /insights/summary) ---

export interface InsightsCapabilities {
  mode: "llm" | "deterministic";
  model: string;
}

export interface PageSummary {
  page: string;
  summary: string;
  /** Optional at runtime: a degraded/proxy response may omit them. */
  highlights?: string[];
  evidence_notes?: string[];
  mode: "llm" | "deterministic";
  model: string;
}

export const insightsApi = {
  capabilities: () =>
    apiFetch<InsightsCapabilities>("/api/v1/insights/capabilities"),
  summary: (input: { page: string; title: string; payload: Record<string, unknown> }) =>
    apiFetch<PageSummary>("/api/v1/insights/summary", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }),
};

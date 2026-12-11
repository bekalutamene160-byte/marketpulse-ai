/**
 * Connection-state store (v8.2) — the honest "is the backend there?" signal.
 *
 * The outage that motivated this: the database became unreachable and EVERY
 * tab spun forever; the user had no way to know the problem was connectivity,
 * not the app. `apiFetch` reports every outcome here; `ConnectionBanner`
 * renders it — amber when degraded (503 SERVICE_UNAVAILABLE: the database is
 * waking or unreachable), red when the API itself cannot be reached — with a
 * Retry that re-probes /health/live. Plain language, no error codes in faces.
 */

export type ConnectionState = "ok" | "degraded" | "unreachable";

type Listener = (state: ConnectionState, since: number) => void;

let state: ConnectionState = "ok";
let since = Date.now();
const listeners = new Set<Listener>();

export function markConnectionState(next: ConnectionState): void {
  if (next === state) return;
  state = next;
  since = Date.now();
  for (const listener of listeners) listener(state, since);
}

export function currentConnectionState(): ConnectionState {
  return state;
}

/** Reset to ok (e.g. after a successful manual retry probe). */
export function resetConnectionState(): void {
  markConnectionState("ok");
}

export function subscribeConnectionState(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

// v9.6.1: 10 s fail-fast (was 30 s). During the live Neon outage every query
// hung the full timeout before erroring, which made every page feel frozen;
// the backend's own connect timeout is 5 s, so anything still pending at 10 s
// is an outage, not slowness — fail fast, show the banner, retry sooner.
export const REQUEST_TIMEOUT_MS = 10_000;

/**
 * v9.7.6: deadline for the discovery endpoints (Global Trends, Customer
 * Voice, competitor discovery). The backend bounds each run to ~8 s and
 * returns partial results, so 30 s leaves generous headroom for slow
 * networks while still failing fast enough to retry. A discovery timeout
 * must NOT mark the whole app unreachable — a slow search is not an outage.
 */
export const DISCOVERY_TIMEOUT_MS = 30_000;

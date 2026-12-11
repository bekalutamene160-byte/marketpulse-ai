/**
 * ConnectionBanner (v8.2) — the honest connectivity status bar.
 *
 * Rendered once under the shell header. Hidden when everything is fine; amber
 * when the API answers 503 SERVICE_UNAVAILABLE (database waking/unreachable —
 * the API's circuit breaker answers instantly now); red when the API itself
 * cannot be reached (backend down, or this machine's network/DNS is blocking
 * Neon/Upstash — the exact outage that motivated the banner). Retry re-probes
 * /health/live and clears itself on success.
 */

import { useEffect, useState } from "react";

import { fetchLive } from "../lib/api";
import {
  currentConnectionState,
  markConnectionState,
  subscribeConnectionState,
  type ConnectionState,
} from "../lib/connection";

const COPY: Record<Exclude<ConnectionState, "ok">, { title: string; body: string; tone: string }> = {
  degraded: {
    title: "The database is not answering yet",
    body: "Neon may be paused (free tier sleeps) or unreachable. The API is up — pages that need data will retry. If this persists, check your internet/VPN, then Monitoring > System status.",
    tone: "mp-connection-warning",
  },
  unreachable: {
    title: "Cannot reach the MarketPulse services",
    body: "The API did not respond. Check that the backend is running and your internet/VPN/DNS works (cloud databases need a normal network path), then open Monitoring > System status.",
    tone: "mp-connection-error",
  },
};

export function ConnectionBanner() {
  const [state, setState] = useState<ConnectionState>(currentConnectionState());
  const [retrying, setRetrying] = useState(false);

  useEffect(() => {
    const unsubscribe = subscribeConnectionState((next) => {
      setState(next);
    });
    return unsubscribe;
  }, []);

  if (state === "ok") return null;

  const copy = COPY[state === "unreachable" ? "unreachable" : "degraded"];

  async function retry(): Promise<void> {
    setRetrying(true);
    try {
      await fetchLive();
      markConnectionState("ok");
    } catch {
      // keep the banner; the state was already updated by the failed fetch
    } finally {
      setRetrying(false);
    }
  }

  return (
    <div className={`mb-4 rounded-lg border px-4 py-3 ${copy.tone}`} role="status" aria-live="polite">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <p className="text-sm font-semibold">{copy.title}</p>
          <p className="mt-1 text-xs leading-relaxed opacity-90">{copy.body}</p>
        </div>
        <button
          type="button"
          onClick={() => void retry()}
          disabled={retrying}
          className="shrink-0 rounded-md border border-current px-3 py-1.5 text-sm font-medium hover:bg-white/60 disabled:opacity-60"
        >
          {retrying ? "Retrying…" : "Retry now"}
        </button>
      </div>
    </div>
  );
}

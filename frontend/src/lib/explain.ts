/**
 * Plain-language error explanations (v7, the "easy to understand when something
 * breaks" requirement): every stable error envelope code gets a HINT that tells
 * the user what to do next — written for the owner, not the engineer. Screens
 * render `${message} — ${hint}` instead of a bare code+message.
 */

import { ApiError } from "./api";

export interface ErrorExplanation {
  /** The server's human message (or a fallback). */
  message: string;
  /** A next-step hint in plain language; null when the message already says it. */
  hint: string | null;
}

const HINTS: Record<string, string> = {
  CONFLICT: "That entry already exists. Open the matching page to use it, or change what you typed.",
  RATE_LIMITED: "Too many attempts in a short time. Wait about a minute, then try again.",
  UNAUTHORIZED: "Your session expired or was not recognized. Sign in again and you will continue where you left off.",
  FORBIDDEN: "Your role does not allow this action. Ask the workspace owner if you need it.",
  NOT_FOUND: "That item no longer exists (or belongs to a different workspace). Refresh the page to see the current data.",
  NETWORK: "The API is unreachable. Check that the backend window is running, then retry.",
  SERVICE_UNAVAILABLE: "A required service is not ready yet (usually the database waking up). Wait a few seconds and retry.",
  VALIDATION_ERROR: "One of the fields is not acceptable — fix the highlighted value and submit again.",
  INTERNAL_ERROR: "Something unexpected failed on the server. The request ID in the log (e.g. in the API window) pinpoints the exact line.",
};

export function explainError(error: unknown): ErrorExplanation {
  if (error instanceof ApiError) {
    const hint = HINTS[error.code] ?? null;
    return { message: error.message, hint: hint ?? null };
  }
  return { message: "Something went wrong. Please try again.", hint: null };
}

/** One-line combination most screens render. */
export function explainInline(error: unknown): string {
  const { message, hint } = explainError(error);
  return hint === null ? message : `${message} — ${hint}`;
}

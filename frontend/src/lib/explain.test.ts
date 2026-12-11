/**
 * v7: plain-language error explanations. The production driver: an owner saw
 * `CONFLICT: email=...` style output and had no next step. Every stable error
 * code now carries a HINT that names the next action.
 */

import { ApiError } from "./api";
import { explainError, explainInline } from "./explain";

function apiError(code: string, message: string, status = 0): ApiError {
  return new ApiError(code, message, status, "req-test");
}

describe("explainError", () => {
  it("attaches the duplicate-entry hint to CONFLICT", () => {
    const explained = explainError(apiError("CONFLICT", "A store at http://localhost:8901 is already connected."));
    expect(explained.message).toContain("already connected");
    expect(explained.hint).toContain("already exists");
  });

  it("attaches the rate-limit hint to RATE_LIMITED", () => {
    const explained = explainError(apiError("RATE_LIMITED", "Too many attempts."));
    expect(explained.hint).toContain("Wait about a minute");
  });

  it("attaches the sign-in-again hint to UNAUTHORIZED", () => {
    const explained = explainError(apiError("UNAUTHORIZED", "Authentication is required."));
    expect(explained.hint).toContain("Sign in again");
  });

  it("attaches the backend-running hint to NETWORK", () => {
    const explained = explainError(apiError("NETWORK", "Could not reach the API."));
    expect(explained.hint).toContain("backend window");
  });

  it("returns no hint for codes without a mapping", () => {
    expect(explainError(apiError("SOMETHING_NEW", "Mysterious failure.")).hint).toBeNull();
  });

  it("handles non-ApiError values with a generic message", () => {
    const explained = explainError(new TypeError("boom"));
    expect(explained.message).toContain("Something went wrong");
    expect(explained.hint).toBeNull();
  });

  it("explainInline appends the hint as one line", () => {
    const line = explainInline(apiError("CONFLICT", "Already exists."));
    expect(line).toBe("Already exists. — That entry already exists. Open the matching page to use it, or change what you typed.");
  });
});

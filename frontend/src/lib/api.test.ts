/**
 * API client tests: the error envelope contract, CSRF header attachment, and
 * credential sending — the three behaviors every screen depends on.
 */

import { afterEach, beforeEach, describe, expect, it, vi , type Mock } from "vitest";

import { ApiError, authApi, apiFetch } from "./api";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("apiFetch", () => {
  beforeEach(() => {
    document.cookie = "mp_csrf=csrf-value; path=/";
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    document.cookie = "mp_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  });

  it("parses the stable error envelope into ApiError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        Promise.resolve(
          json(
            { error: { code: "UNAUTHORIZED", message: "Email or password is incorrect.", request_id: "abc" } },
            401,
          ),
        ),
      ),
    );
    const error = await apiFetch("/api/v1/auth/login", { method: "POST", body: {} }).catch(
      (e: unknown) => e,
    );
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.code).toBe("UNAUTHORIZED");
    expect(apiError.message).toBe("Email or password is incorrect.");
    expect(apiError.status).toBe(401);
    expect(apiError.requestId).toBe("abc");
  });

  it("attaches the CSRF header on state-changing requests", async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url =
        typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      return Promise.resolve(json({ ok: true, url, init }));
    });
    vi.stubGlobal("fetch", fetchMock);

    await authApi.logout();
    const init = fetchMock.mock.calls[0]?.[1];
    const headers = init?.headers as Record<string, string>;
    expect(headers["X-CSRF-Token"]).toBe("csrf-value");
    expect(init?.credentials).toBe("include");
  });

  it("does NOT attach a CSRF header to reads", async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url =
        typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      return Promise.resolve(json({ ok: true, url, init }));
    });
    vi.stubGlobal("fetch", fetchMock);

    await apiFetch("/api/v1/health/live");
    const init = fetchMock.mock.calls[0]?.[1];
    expect(init?.headers).toEqual({});
  });

  it("turns a network failure into an honest NETWORK error", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));
    const error = await apiFetch("/api/v1/health/live").catch((e: unknown) => e);
    expect((error as ApiError).code).toBe("NETWORK");
    expect((error as ApiError).message).toContain("Could not reach the API");
  });

  it("encodes object bodies once and passes pre-stringified bodies byte-for-byte", async () => {
    const fetchMock = vi.fn(() => Promise.resolve(json({ ok: true })));
    vi.stubGlobal("fetch", fetchMock);

    await apiFetch("/api/v1/reports", { method: "POST", body: { kind: "market_snapshot" } });
    await apiFetch("/api/v1/analyst/conversations/c1/messages", {
      method: "POST",
      body: JSON.stringify({ question: "What do I sell?" }),
    });
    const calls = fetchMock.mock.calls as unknown as Array<[RequestInfo | URL, RequestInit | undefined]>;
    const first = calls[0]?.[1];
    const second = calls[1]?.[1];
    // a double-encoded body would arrive as a quoted JSON string and 422 server-side
    expect(first?.body).toBe('{"kind":"market_snapshot"}');
    expect(second?.body).toBe('{"question":"What do I sell?"}');
  });
});

describe("authApi.me", () => {
  it("returns the parsed session payload", async () => {
    const payload = {
      user: { id: "u1", email: "a@b.c", created_at: "2026-01-01T00:00:00Z" },
      active_organization: { id: "o1", slug: "acme", display_name: "Acme", is_demo: false },
      memberships: [{ organization_id: "o1", slug: "acme", display_name: "Acme", role: "owner" }],
    };
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(json(payload))));
    const me = await authApi.me();
    expect(me.user.email).toBe("a@b.c");
    expect(me.memberships).toHaveLength(1);
  });
});

describe("v6 dual-mode session token (Bearer fallback)", () => {
  beforeEach(() => {
    sessionStorage.clear();
    document.cookie = "mp_csrf=csrf-value; path=/";
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    sessionStorage.clear();
    document.cookie = "mp_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  });

  function echoFetch(): Mock<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>> {
    return vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url =
        typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      return Promise.resolve(json({ ok: true, url, init }));
    });
  }

  it("stores the login-returned token in sessionStorage and sends it as Bearer", async () => {
    const fetchMock = echoFetch();
    vi.stubGlobal("fetch", fetchMock);

    // First call: login returns the raw session token (MP_EXPOSE_SESSION_TOKEN on).
    fetchMock.mockImplementationOnce(() =>
      Promise.resolve(json({ user: {}, organization_id: null, session_token: "tok-abc" })),
    );
    await authApi.login({ email: "a@b.c", password: "pw" });
    expect(sessionStorage.getItem("mp_session_token")).toBe("tok-abc");

    // Next call carries the token as Authorization even though no cookie exists.
    await authApi.me();
    const init = fetchMock.mock.calls[1]?.[1];
    const headers = init?.headers as Record<string, string>;
    expect(headers["Authorization"]).toBe("Bearer tok-abc");
  });

  it("keeps the cookie-only shape when the body carries no token", async () => {
    const fetchMock = echoFetch();
    vi.stubGlobal("fetch", fetchMock);

    fetchMock.mockImplementationOnce(() =>
      Promise.resolve(json({ user: {}, organization_id: null })),
    );
    await authApi.login({ email: "a@b.c", password: "pw" });
    expect(sessionStorage.getItem("mp_session_token")).toBeNull();

    await authApi.me();
    const headers = (fetchMock.mock.calls[1]?.[1])?.headers as Record<string, string>;
    expect(headers["Authorization"]).toBeUndefined();
  });

  it("clears the stored token on logout", async () => {
    const fetchMock = echoFetch();
    vi.stubGlobal("fetch", fetchMock);
    sessionStorage.setItem("mp_session_token", "tok-abc");

    await authApi.logout();
    expect(sessionStorage.getItem("mp_session_token")).toBeNull();
  });
});

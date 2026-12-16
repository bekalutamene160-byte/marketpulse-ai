/**
 * Analyst page tests (Phase 12, blueprint §13.8): suggested questions, cited
 * answers with observation timestamps, the abstention card, the honest
 * capabilities banner, and the workspace-memory editor (save/forget).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AnalystPage } from "./AnalystPage";
import { ApiError, type AnalystConversation, type AnalystMessage } from "../../lib/api";

const CITED: AnalystMessage = {
  id: "m2",
  conversation_id: "c1",
  role: "analyst",
  content: "Here is what the stored evidence shows (catalogue):\n- Zenbook 14",
  run_id: "r1",
  citations: [
    {
      entity_type: "product",
      entity_id: "11111111-1111-1111-1111-111111111111",
      label: "Zenbook 14",
      url: "https://retailer.example/products/zenbook-14",
      observed_at: "2026-11-25T10:00:00+00:00",
    },
  ],
  abstention: null,
  created_at: "2026-11-25T12:00:00Z",
};

const ABSTAINED: AnalystMessage = {
  id: "m3",
  conversation_id: "c1",
  role: "analyst",
  content: "I cannot answer that from the stored evidence: the opportunity lookup returned no rows.",
  run_id: "r2",
  citations: [],
  abstention: "no_evidence",
  created_at: "2026-11-25T12:01:00Z",
};

const state = {
  conversations: [{ id: "c1", title: "catalogue", user_id: "u1", created_at: "x", updated_at: "x" }] as AnalystConversation[],
  thread: [CITED, ABSTAINED] as AnalystMessage[],
  streamShouldFail: false,
  askCalls: 0,
};

vi.mock("../../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../../lib/api")>("../../lib/api");
  return {
    ...actual,
    analystApi: {
      conversations: vi.fn(() => Promise.resolve(state.conversations)),
      runs: vi.fn(() => Promise.resolve([{
        id: "r1",
        conversation_id: "c1",
        provider: "deterministic",
        model: "deterministic-stub",
        prompt_version: "analyst-v3",
        status: "succeeded",
        question: "What do I sell in laptops?",
        answer_text: "Zenbook 14 is in the catalogue.",
        abstention: null,
        citations: [{ entity_type: "product", entity_id: "p1", label: "Zenbook 14", url: "https://retailer.example/products/zenbook-14", observed_at: "2026-11-25T10:00:00Z" }],
        tool_calls: [{ name: "search_catalogue", latency_ms: 42, ok: true, rows: 1, error: null }],
        token_usage: null,
        latency_ms: 150,
        error_code: null,
        created_at: "2026-11-25T12:00:00Z",
      }])),
      detail: vi.fn(() => Promise.resolve({ conversation: state.conversations[0], messages: state.thread })),
      ask: vi.fn((id: string, question: string) => {
        state.askCalls += 1;
        state.thread.push({
          id: `m-${String(state.thread.length + 1)}`,
          conversation_id: id,
          role: "user",
          content: question,
          run_id: null,
          citations: [],
          abstention: null,
          created_at: "2026-11-25T12:02:00Z",
        });
        return Promise.resolve({ message: state.thread[state.thread.length - 1], run: { id: "r9" } as never });
      }),
      streamAsk: vi.fn((id: string, question: string, handlers: {
        onStart: () => void;
        onDelta: (text: string) => void;
        onDone: (payload: { message: AnalystMessage; run: unknown }) => void;
      }) => {
        if (state.streamShouldFail) {
          return Promise.reject(new ApiError("NETWORK", "stream broken", 0, "-"));
        }
        const base = state.thread.length;
        const persisted: AnalystMessage = {
          id: `m-${String(base + 1)}`,
          conversation_id: id,
          role: "analyst",
          content: "Live-streamed: stored answer preview",
          run_id: "r9",
          citations: [],
          abstention: null,
          created_at: "2026-11-25T12:02:00Z",
        };
        const asked: AnalystMessage = {
          id: `m-${String(base + 2)}`,
          conversation_id: id,
          role: "user",
          content: question,
          run_id: null,
          citations: [],
          abstention: null,
          created_at: "2026-11-25T12:02:00Z",
        };
        handlers.onStart();
        handlers.onDelta("Live-streamed: ");
        handlers.onDelta("stored answer preview");
        handlers.onDone({ message: persisted, run: { id: "r9" } });
        state.thread.push(persisted, asked);
        return Promise.resolve();
      }),
      memories: vi.fn(() =>
        Promise.resolve([
          { key: "preferred_market", content: "US west coast", provenance: "owner entry via AI Analyst", updated_at: "x" },
        ]),
      ),
      setMemory: vi.fn(() =>
        Promise.resolve({ key: "k", content: "c", provenance: "p", updated_at: "x" }),
      ),
      forgetMemory: vi.fn(() => Promise.resolve({ status: "deleted", key: "preferred_market" })),
      capabilities: vi.fn(() =>
        Promise.resolve({
          agent_kind: "deterministic",
          provider: "stub",
          model: "deterministic-stub",
          prompt_version: "analyst-v3",
          limitations:
            "Answers are grounded in cited workspace records. Approved public-search tools can provide external discovery leads, but these do not prove local demand or sales. The agent cannot browse arbitrary URLs, run code, or access another tenant's data.",
        }),
      ),
      createConversation: vi.fn(() => Promise.resolve(state.conversations[0])),
      run: vi.fn(() => Promise.resolve({ id: "r1" } as never)),
    },
  };
});

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AnalystPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  state.thread = [CITED, ABSTAINED];
  state.streamShouldFail = false;
  state.askCalls = 0;
  vi.clearAllMocks();
});

describe("AnalystPage", () => {
  it("shows the honest capabilities banner and suggested questions", async () => {
    renderPage();
    // v9.7.4: the intro note shows only the FIRST sentence of the backend's
    // limitations paragraph — the owner asked for short, relevant notes.
    expect(
      await screen.findByText(/grounded in cited workspace records/),
    ).toBeInTheDocument();
    expect(screen.getByText("Suggested questions")).toBeInTheDocument();
    // v10.4: deterministic is the deliberate shipped mode — the banner
    // presents it as the first-class analyst it is (provider label included).
    expect(
      await screen.findByText("Deterministic analyst · instant evidence-grounded answers (stub)"),
    ).toBeInTheDocument();
    expect(screen.getByText("List my catalogue products with their latest prices.")).toBeInTheDocument();
  });

  it("shows persisted execution history with tool and citation details", async () => {
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByText("Execution history")).toBeInTheDocument();
    // Wait for the runs query to resolve before asserting row content
    // (the section header renders during loading; rows arrive async).
    expect(await screen.findByText("What do I sell in laptops?")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Details" }));
    expect(screen.getByText("Stored answer")).toBeInTheDocument();
    expect(screen.getByText("search_catalogue")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "open source" })).toHaveAttribute("href", "https://retailer.example/products/zenbook-14");
  });

  it("renders cited answers with observation timestamps and the abstention card", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByText("catalogue"));
    expect(await screen.findByText(/stored evidence shows/)).toBeInTheDocument();
    expect(screen.getByText(/\[1\] Zenbook 14 · product · observed 2026-11-25/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "open exact source" })).toHaveAttribute(
      "href",
      "https://retailer.example/products/zenbook-14",
    );
    expect(screen.getByText("abstained: no evidence")).toBeInTheDocument();
  });

  it("saves and forgets workspace memories", async () => {
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByText(/preferred_market/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Memory key"), "excluded_brands");
    await user.type(screen.getByLabelText("Memory content"), "brand X");
    await user.click(screen.getByRole("button", { name: "Save memory" }));
    expect(screen.getByLabelText("Memory key")).toHaveValue("");
    await user.click(screen.getByRole("button", { name: "Forget memory preferred_market" }));
    expect(screen.getByLabelText("Forget memory preferred_market")).toBeInTheDocument();
  });

  it("sends the typed question through the ask box", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByText("catalogue"));
    await user.type(screen.getByLabelText("Question"), "Any trend signals worth watching?");
    await user.click(screen.getByRole("button", { name: "Ask" }));
    expect(screen.getByText("Any trend signals worth watching?")).toBeInTheDocument();
  });

  it("streams the answer over SSE without calling the synchronous ask (§13.8)", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByText("catalogue"));
    await user.type(screen.getByLabelText("Question"), "What do I sell?");
    await user.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByText(/Live-streamed: stored answer preview/)).toBeInTheDocument();
    expect(state.askCalls).toBe(0);
    expect(screen.queryByLabelText("Streaming answer")).toBeNull(); // done clears the stream bubble
  });

  it("falls back to the synchronous ask when the stream fails", async () => {
    state.streamShouldFail = true;
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByText("catalogue"));
    await user.type(screen.getByLabelText("Question"), "Any trend signals?");
    await user.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByText("Any trend signals?")).toBeInTheDocument();
    expect(state.askCalls).toBe(1);
    expect(screen.queryByLabelText("Streaming answer")).toBeNull();
  });
});

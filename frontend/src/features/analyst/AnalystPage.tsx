/**
 * AI Analyst page (Phase 12 blueprint §13.8; Phase 15 presentation redesign).
 *
 * The behavior contract is unchanged: suggested questions grounded in the
 * connected data, conversation history, SSE streaming with the synchronous
 * fallback, answers with INLINE CITATIONS (evidence ids + observation
 * timestamps), the abstention card, and the workspace-memory editor. The
 * presentation is now a real analyst workspace: a conversation rail, a chat
 * thread with role-distinct bubbles and outcome pills, an evidence strip per
 * answer, a pinned composer, and a hero empty state.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { EmptyState, PageIntro, Pill, SectionCard, SourceLink } from "../../components/research";
import {
  analystApi,
  ApiError,
  type AnalystConversation,
  type AnalystMessage,
  type AnalystProgressEvent,
  type AnalystRun,
} from "../../lib/api";

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong.";
}

// v9.7.4: the owner asked for a FEW major recommended questions instead of a
// wall of suggestions; the analyst answers everything else free-form.
const SUGGESTIONS = [
  "Give me an overview of my workspace.",
  "List my catalogue products with their latest prices.",
  "Summarize my registered competitors.",
  "Which opportunities have the strongest evidence?",
  "What customer feedback themes are saved?",
];

const SUGGESTION_ICONS = ["📊", "🗂️", "⚖️", "🎯", "💬"];

/** One-sentence note: the backend's limitations text is a full paragraph. */
function firstSentence(text: string): string {
  const first = text.split(". ")[0];
  return first !== undefined && first.length > 0 ? `${first}.` : text;
}

function outcomeOf(message: AnalystMessage): { pill: "ok" | "warn" | "error" | "info"; label: string } | null {
  if (message.role !== "analyst") return null;
  if (message.abstention) {
    return { pill: "warn", label: `abstained: ${message.abstention.replace("_", " ")}` };
  }
  if (message.citations.length > 0) {
    return { pill: "ok", label: "grounded · cited evidence" };
  }
  if (message.content.startsWith("The AI Analyst could not")) {
    return { pill: "error", label: "answer not accepted" };
  }
  if (message.content.startsWith("The AI Analyst")) {
    return { pill: "info", label: "provider unavailable" };
  }
  return null;
}

function CitationList({ message }: { message: AnalystMessage }) {
  if (message.citations.length === 0) return null;
  return (
    <div className="mt-3 rounded-lg border border-navy-700/70 bg-navy-900/60 px-3 py-2" aria-label="Evidence citations">
      <p className="text-[11px] font-semibold uppercase tracking-wide text-gold-300/90">
        Evidence
      </p>
      <ul className="mt-1.5 flex flex-col gap-1">
        {message.citations.slice(0, 6).map((citation, index) => (
          <li key={`${citation.entity_id}-${String(index)}`} className="text-xs text-ink-300">
            [{index + 1}] {citation.label} · {citation.entity_type}
            {citation.observed_at ? ` · observed ${citation.observed_at.slice(0, 10)}` : ""}
            {citation.url ? <span className="ml-2 inline-flex"><SourceLink href={citation.url}>open exact source</SourceLink></span> : <span className="ml-2 text-ink-500">no external source URL attached to this record</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}

function MessageBubble({ message }: { message: AnalystMessage }) {
  const outcome = outcomeOf(message);
  if (message.role === "user") {
    return (
      <li className="flex justify-end" aria-label="Your question">
        <div className="mp-bubble-user max-w-[85%] px-4 py-2.5 text-sm text-ink-100 shadow-glow">
          {message.content}
        </div>
      </li>
    );
  }
  return (
    <li className="flex justify-start">
      <div
        className={`mp-bubble-ai max-w-[90%] px-4 py-3 shadow-glow ${
          message.abstention
            ? "border-amber-700/60 bg-amber-900/20"
            : "border-navy-700 bg-navy-850/80"
        }`}
      >
        <div className="flex flex-wrap items-center gap-2">
          <span
            aria-hidden
            className="flex h-5 w-5 items-center justify-center rounded-full bg-gold-500/15 text-[10px] font-bold text-gold-300"
          >
            AI
          </span>
          {outcome !== null ? <Pill tone={outcome.pill}>{outcome.label}</Pill> : null}
        </div>
        <p className="mt-2 whitespace-pre-line text-sm leading-relaxed text-ink-200">
          {message.content}
        </p>
        <CitationList message={message} />
      </div>
    </li>
  );
}


function runStatusTone(status: string): "ok" | "warn" | "error" | "info" {
  if (status === "succeeded") return "ok";
  if (status === "abstained") return "warn";
  if (status === "failed") return "error";
  return "info";
}

function formatRunDate(value: string): string {
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime())
    ? value
    : parsed.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function RunHistory({
  runs,
  loading,
  errorText,
  onOpenConversation,
}: {
  runs: AnalystRun[];
  loading: boolean;
  errorText: string | null;
  onOpenConversation: (conversationId: string) => void;
}) {
  const [expandedId, setExpandedId] = useState<string | null>(null);
  return (
    <section className="rounded-xl border border-navy-700 bg-navy-900/80 p-4 shadow-glow" aria-label="Analyst run history">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-ink-100">Execution history</h2>
          <p className="mt-1 text-xs text-ink-400">Persisted analyst runs, outcomes, evidence and tool activity — newest first</p>
        </div>
        <Pill tone="info">{String(runs.length)} recent runs</Pill>
      </div>
      {loading ? <p className="mt-3 text-xs text-ink-400">Loading execution history…</p> : null}
      {errorText !== null ? <p role="alert" className="mt-3 text-xs text-rose-300">History could not be loaded: {errorText}</p> : null}
      {!loading && errorText === null && runs.length === 0 ? (
        <p className="mt-3 text-xs text-ink-400">No analyst runs recorded yet. Your questions will appear here with their evidence and execution details.</p>
      ) : null}
      <ol className="mt-3 flex flex-col gap-2">
        {runs.map((run) => {
          const expanded = expandedId === run.id;
          const callsOk = run.tool_calls.filter((call) => call.ok).length;
          return (
            <li key={run.id} className="rounded-lg border border-navy-700 bg-navy-950/40 p-3">
              <div className="flex flex-col gap-2 md:flex-row md:items-start md:justify-between">
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium text-ink-100">{run.question}</p>
                  <p className="mt-1 text-[11px] text-ink-400">
                    {formatRunDate(run.created_at)} · {run.provider} / {run.model} · {run.latency_ms === null ? "latency unavailable" : `${String(run.latency_ms)} ms`}
                  </p>
                  <p className="mt-1 text-[11px] text-ink-500">
                    {String(run.tool_calls.length)} tool call(s) · {String(callsOk)} successful · {String(run.citations.length)} citation(s) · prompt {run.prompt_version}
                  </p>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  <Pill tone={runStatusTone(run.status)}>{run.status}</Pill>
                  <button
                    type="button"
                    className="rounded border border-navy-600 px-2 py-1 text-[11px] text-ink-200 hover:bg-navy-800"
                    onClick={() => { setExpandedId(expanded ? null : run.id); }}
                    aria-expanded={expanded}
                  >
                    {expanded ? "Hide details" : "Details"}
                  </button>
                  <button
                    type="button"
                    className="rounded border border-gold-500/30 px-2 py-1 text-[11px] text-gold-300 hover:bg-gold-500/10"
                    onClick={() => { onOpenConversation(run.conversation_id); }}
                  >
                    Open thread
                  </button>
                </div>
              </div>
              {expanded ? (
                <div className="mt-3 grid gap-3 border-t border-navy-700 pt-3 md:grid-cols-2">
                  <div>
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-ink-400">Stored answer</p>
                    <p className="mt-1 whitespace-pre-line text-xs leading-relaxed text-ink-200">{run.answer_text ?? "No answer text was persisted."}</p>
                    {run.abstention ? <p className="mt-2 text-[11px] text-amber-300">Abstention: {run.abstention}</p> : null}
                    {run.error_code ? <p className="mt-1 text-[11px] text-rose-300">Error: {run.error_code}</p> : null}
                  </div>
                  <div>
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-ink-400">Evidence citations</p>
                    {run.citations.length > 0 ? (
                      <ul className="mt-1 flex flex-col gap-1">
                        {run.citations.map((citation, index) => (
                          <li key={`${citation.entity_id}-${String(index)}`} className="text-xs text-ink-300">
                            {citation.label}{citation.observed_at ? ` · ${citation.observed_at.slice(0, 10)}` : ""}
                            {citation.url ? <span className="ml-2 inline-flex"><SourceLink href={citation.url}>open source</SourceLink></span> : null}
                          </li>
                        ))}
                      </ul>
                    ) : <p className="mt-1 text-xs text-ink-500">No citations were attached to this run.</p>}
                  </div>
                  <div className="md:col-span-2">
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-ink-400">Tool execution</p>
                    {run.tool_calls.length > 0 ? (
                      <ul className="mt-1 grid gap-1 sm:grid-cols-2">
                        {run.tool_calls.map((call, index) => (
                          <li key={`${call.name}-${String(index)}`} className="flex items-center justify-between gap-2 rounded border border-navy-700 px-2 py-1.5 text-[11px]">
                            <span className="text-ink-200">{call.name}</span>
                            <span className={call.ok ? "text-emerald-300" : "text-rose-300"}>{call.ok ? "OK" : call.error ?? "failed"} · {String(call.latency_ms)} ms{call.rows === null ? "" : ` · ${String(call.rows)} rows`}</span>
                          </li>
                        ))}
                      </ul>
                    ) : <p className="mt-1 text-xs text-ink-500">No tool calls were recorded.</p>}
                  </div>
                </div>
              ) : null}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function MemoryEditor() {
  const queryClient = useQueryClient();
  const memories = useQuery({
    queryKey: ["analyst-memories"],
    queryFn: () => analystApi.memories(),
  });
  const [key, setKey] = useState("");
  const [content, setContent] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: () => analystApi.setMemory(key.trim().toLowerCase(), content),
    onSuccess: () => {
      setActionError(null);
      setKey("");
      setContent("");
      void queryClient.invalidateQueries({ queryKey: ["analyst-memories"] });
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const forget = useMutation({
    mutationFn: (memoryKey: string) => analystApi.forgetMemory(memoryKey),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["analyst-memories"] }),
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const inputClass =
    "w-full rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-100 placeholder:text-ink-500";
  const buttonClass =
    "rounded-md border border-navy-600 px-3 py-1.5 text-sm text-ink-100 transition hover:border-gold-500/50 hover:bg-navy-800 disabled:opacity-50";

  return (
    <details className="rounded-xl border border-navy-700 bg-navy-900/80 shadow-glow" aria-label="Workspace memory">
      <summary className="cursor-pointer select-none px-4 py-3 text-sm font-semibold text-ink-100">
        Workspace memory
        <span className="ml-2 text-xs font-normal text-ink-400">
          context the analyst may use — never a source for exact data
        </span>
      </summary>
      <div className="border-t border-navy-700/70 p-4">
        <ul className="flex flex-col gap-2">
          {(memories.data ?? []).map((memory) => (
            <li key={memory.key} className="flex items-center justify-between gap-2">
              <span className="text-xs text-ink-300">
                <span className="font-medium text-ink-100">{memory.key}</span> — {memory.content}
              </span>
              <button
                type="button"
                className={buttonClass}
                onClick={() => { forget.mutate(memory.key); }}
                aria-label={`Forget memory ${memory.key}`}
              >
                Forget
              </button>
            </li>
          ))}
          {(memories.data ?? []).length === 0 ? (
            <li className="text-xs text-ink-400">No workspace memories yet.</li>
          ) : null}
        </ul>
        <div className="mt-3 flex flex-col gap-2 md:flex-row">
          <input
            className={inputClass}
            value={key}
            onChange={(event) => { setKey(event.target.value); }}
            placeholder="key (e.g. preferred_market)"
            aria-label="Memory key"
          />
          <input
            className={inputClass}
            value={content}
            onChange={(event) => { setContent(event.target.value); }}
            placeholder="what should the analyst remember?"
            aria-label="Memory content"
          />
          <button
            type="button"
            className={buttonClass}
            disabled={!key || !content || save.isPending}
            onClick={() => { save.mutate(); }}
          >
            Save memory
          </button>
        </div>
        {actionError !== null ? (
          <p role="alert" className="mt-2 rounded border border-rose-700 bg-rose-900/40 p-2 text-xs text-rose-200">
            {actionError}
          </p>
        ) : null}
      </div>
    </details>
  );
}

export function AnalystPage() {
  const queryClient = useQueryClient();
  const conversations = useQuery({
    queryKey: ["analyst-conversations"],
    queryFn: () => analystApi.conversations(),
  });
  const capabilities = useQuery({
    queryKey: ["analyst-capabilities"],
    queryFn: () => analystApi.capabilities(),
  });
  const runHistory = useQuery({
    queryKey: ["analyst-runs"],
    queryFn: () => analystApi.runs(50),
  });
  const [activeId, setActiveId] = useState<string | null>(null);
  const [question, setQuestion] = useState("");
  const [streamingText, setStreamingText] = useState<string | null>(null);
  // v9.7.4: live tool-call trace from the stream's ``progress`` events — the
  // owner can now SEE the analyst searching while the pipeline runs.
  const [progressSteps, setProgressSteps] = useState<AnalystProgressEvent[]>([]);
  const [actionError, setActionError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const threadEnd = useRef<HTMLDivElement | null>(null);

  const removeConversation = useMutation({
    mutationFn: (id: string) => analystApi.deleteConversation(id),
    onSuccess: (_data, id) => {
      setActionError(null);
      if (activeId === id) setActiveId(null);
      void queryClient.invalidateQueries({ queryKey: ["analyst-conversations"] });
      void queryClient.invalidateQueries({ queryKey: ["analyst-runs"] });
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const thread = useQuery({
    queryKey: ["analyst-thread", activeId],
    queryFn: () => analystApi.detail(activeId as string),
    enabled: activeId !== null,
  });

  const ask = useMutation({
    mutationFn: (input: { id: string; question: string }) =>
      analystApi.ask(input.id, input.question),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["analyst-thread", activeId] });
      void queryClient.invalidateQueries({ queryKey: ["analyst-conversations"] });
      void queryClient.invalidateQueries({ queryKey: ["analyst-runs"] });
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  useEffect(() => {
    // jsdom (tests) has no scrollIntoView; real browsers do.
    if (
      threadEnd.current &&
      typeof threadEnd.current.scrollIntoView === "function"
    ) {
      threadEnd.current.scrollIntoView({ block: "end" });
    }
  }, [thread.data?.messages.length, ask.isSuccess]);

  const runAsk = (conversationId: string, trimmed: string) => {
    // §13.8 presentation streaming: the server persists first, then the stored
    // answer streams as deltas; ANY failure falls back to the synchronous ask,
    // so the answer always lands exactly once either way.
    if (typeof analystApi.streamAsk !== "function") {
      ask.mutate({ id: conversationId, question: trimmed });
      return;
    }
    void analystApi
      .streamAsk(conversationId, trimmed, {
        onStart: () => { setStreamingText(""); setProgressSteps([]); },
        onProgress: (event) => {
          setProgressSteps((current) => [...current, event]);
        },
        onDelta: (text) => { setStreamingText((current) => (current ?? "") + text); },
        onDone: () => {
          setStreamingText(null);
          setProgressSteps([]);
          setActionError(null);
          void queryClient.invalidateQueries({ queryKey: ["analyst-thread", conversationId] });
          void queryClient.invalidateQueries({ queryKey: ["analyst-conversations"] });
          void queryClient.invalidateQueries({ queryKey: ["analyst-runs"] });
        },
      })
      .catch(() => {
        setStreamingText(null);
        setProgressSteps([]);
        ask.mutate({ id: conversationId, question: trimmed });
      });
  };

  const start = async (firstQuestion?: string) => {
    // v9.2 guard: while a create is in flight (it can take seconds on a cold
    // database) every extra click is ignored — the owner's live log showed a
    // double-click creating two identical conversations.
    if (creating) return;
    setCreating(true);
    try {
      const conversation = await analystApi.createConversation(firstQuestion?.slice(0, 60));
      setActiveId(conversation.id);
      await queryClient.invalidateQueries({ queryKey: ["analyst-conversations"] });
      if (firstQuestion) {
        setQuestion("");
        runAsk(conversation.id, firstQuestion);
      }
    } catch (error) {
      setActionError(messageOf(error));
    } finally {
      setCreating(false);
    }
  };

  const submit = () => {
    if (activeId === null) {
      void start(question);
      return;
    }
    const trimmed = question.trim();
    if (!trimmed || ask.isPending || streamingText !== null) return;
    setQuestion("");
    runAsk(activeId, trimmed);
  };

  const messages: AnalystMessage[] = thread.data?.messages ?? [];
  const conversations_list: AnalystConversation[] = conversations.data ?? [];

  return (
    <div className="flex flex-col gap-6">
      <PageIntro
        title="AI market analyst"
        subtitle="Workspace-aware analyst across catalogue, competitors, prices, trends, customer voice, opportunities, sources, and reports."
        note={
          capabilities.data
            ? firstSentence(capabilities.data.limitations)
            : "Answers are grounded in cited workspace records."
        }
      />

      {actionError !== null ? (
        <p role="alert" className="rounded-lg border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">{actionError}</p>
      ) : null}
      {capabilities.isError ? (
        <p role="alert" className="rounded-lg border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">Analyst capability status could not be loaded.</p>
      ) : null}
      {conversations.isError ? (
        <p role="alert" className="rounded-lg border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">Conversation history could not be loaded. Check the API connection before starting a new thread.</p>
      ) : null}

      {capabilities.data ? (
        (() => {
          // v9.8: three honest modes. v10.4: "deterministic" is the DELIBERATE
          // shipped mode (the owner's call after the 2026 free-tier provider
          // cuts), presented as the professional first-class analyst it is —
          // not as a "fallback".
          const mode = capabilities.data.mode ?? capabilities.data.agent_kind;
          const hybrid = mode === "hybrid";
          const llmOnly = mode === "llm";
          const label = hybrid
            ? `Hybrid analyst · deterministic lookups + LLM reasoning (${capabilities.data.provider} / ${capabilities.data.model})`
            : llmOnly
              ? `LLM agent mode · ${capabilities.data.provider} / ${capabilities.data.model}`
              : `Deterministic analyst · instant evidence-grounded answers (${capabilities.data.provider})`;
          return (
            <section
              className={`rounded-xl border p-4 ${
                hybrid
                  ? "border-emerald-700/40 bg-emerald-950/15"
                  : llmOnly
                    ? "border-emerald-700/40 bg-emerald-950/15"
                    : "border-sky-700/40 bg-sky-950/15"
              }`}
              aria-label="Analyst operating mode"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-ink-100">{label}</h2>
                <Pill tone={hybrid || llmOnly ? "ok" : "info"}>
                  {hybrid
                    ? "Both capabilities active"
                    : llmOnly
                      ? "LLM configured"
                      : "Deterministic mode"}
                </Pill>
              </div>
              <p className="mt-1 text-xs text-ink-300">
                {hybrid
                  ? "Lookup questions are answered instantly from stored records; analysis, comparison and why/how questions reason over your data with the LLM. If the provider fails mid-turn, the deterministic capability answers and the run record says so."
                  : llmOnly
                    ? "Every question reasons over your workspace data with the configured provider."
                    : "Every question is answered instantly from your stored evidence with citations — catalogue and price history, competitors, customer voice themes, trends, opportunities, sources, monitoring, and reports. No provider dependency, no waiting, no outages. Operators can enable LLM reasoning with MP_ANALYST_LLM_ENABLED=true plus a provider key."}
              </p>
            </section>
          );
        })()
      ) : null}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[250px_1fr]">
        <aside className="flex flex-col gap-3" aria-label="Conversations">
          <button
            type="button"
            className="w-full rounded-lg border border-gold-500/40 bg-gold-500/10 px-3 py-2 text-sm font-medium text-gold-300 transition hover:bg-gold-500/20 disabled:opacity-60"
            disabled={creating}
            onClick={() => void start()}
          >
            {creating ? "Creating…" : "+ New conversation"}
          </button>
          <ul className="flex max-h-[440px] flex-col gap-1 overflow-y-auto pr-1">
            {conversations_list.map((conversation) => (
              <li key={conversation.id} className="group relative">
                <button
                  type="button"
                  className={`w-full truncate rounded-lg border px-3 py-2 text-left text-xs transition ${
                    conversation.id === activeId
                      ? "border-gold-500/40 bg-navy-800 text-ink-100"
                      : "border-transparent text-ink-300 hover:border-navy-600 hover:bg-navy-800/60"
                  }`}
                  onClick={() => { setActiveId(conversation.id); }}
                >
                  {conversation.title}
                </button>
                <button
                  type="button"
                  className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded border border-rose-900 px-1.5 py-0.5 text-[10px] text-rose-300 opacity-0 transition hover:bg-navy-800 focus:opacity-100 group-hover:opacity-100"
                  disabled={removeConversation.isPending}
                  onClick={() => { removeConversation.mutate(conversation.id); }}
                  aria-label={`Delete conversation ${conversation.title}`}
                >
                  Delete
                </button>
              </li>
            ))}
            {conversations_list.length === 0 ? (
              <li className="text-xs text-ink-400">No conversations yet.</li>
            ) : null}
          </ul>
        </aside>

        <SectionCard
          ariaLabel="Conversation"
          className="flex min-h-[520px] flex-col"
        >
          {activeId === null ? (
            <div className="m-auto flex max-w-lg flex-col items-center gap-4 py-8 text-center">
              <span
                aria-hidden
                className="flex h-12 w-12 items-center justify-center rounded-2xl border border-gold-500/40 bg-gold-500/10 text-xl"
              >
                ✦
              </span>
              <div>
                <h2 className="text-base font-semibold text-ink-100">
                  Suggested questions
                </h2>
                <p className="mt-1 text-xs text-ink-400">
                  Ask a business question — the analyst looks up the records and cites its sources.
                </p>
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {SUGGESTIONS.map((suggestion, index) => (
                  <button
                    key={suggestion}
                    type="button"
                    className="flex items-center gap-2 rounded-lg border border-navy-600 bg-navy-850/70 px-3 py-2.5 text-left text-xs text-ink-200 transition hover:border-gold-500/40 hover:bg-navy-800"
                    disabled={creating}
                    onClick={() => void start(suggestion)}
                  >
                    <span aria-hidden>{SUGGESTION_ICONS[index]}</span>
                    {suggestion}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="flex min-h-[520px] flex-col">
              <ul
                className="flex max-h-[460px] flex-1 flex-col gap-3 overflow-y-auto px-1 py-2"
                aria-label="Messages"
              >
                {thread.isLoading ? <li className="text-xs text-ink-400">Loading conversation…</li> : null}
                {thread.isError ? <li role="alert" className="text-xs text-rose-300">This conversation could not be loaded. Select another thread or retry the page.</li> : null}
                {messages.map((message) => (
                  <MessageBubble key={message.id} message={message} />
                ))}
                {streamingText !== null ? (
                  <li
                    aria-label="Streaming answer"
                    className="flex justify-start"
                  >
                    <div className="max-w-[90%] rounded-2xl rounded-bl-sm border border-navy-700 bg-navy-850/80 px-4 py-3">
                      <div className="flex items-center gap-2">
                        <span
                          aria-hidden
                          className="flex h-5 w-5 items-center justify-center rounded-full bg-gold-500/15 text-[10px] font-bold text-gold-300"
                        >
                          AI
                        </span>
                        <Pill tone="info">analyzing</Pill>
                      </div>
                      {progressSteps.length > 0 ? (
                        <ul aria-label="Analyst progress" className="mt-2 space-y-1">
                          {progressSteps.slice(-4).map((step, index) => (
                            <li
                              key={`${step.phase}-${step.tool}-${String(index)}`}
                              className="flex items-center gap-2 text-xs text-ink-400"
                            >
                              <span aria-hidden className="w-3 text-center">
                                {step.phase === "tool_end" ? (step.ok === false ? "✗" : "✓") : "…"}
                              </span>
                              <span>
                                {step.label}
                                {step.phase === "tool_end" && typeof step.rows === "number"
                                  ? ` (${String(step.rows)} ${step.rows === 1 ? "row" : "rows"})`
                                  : ""}
                              </span>
                            </li>
                          ))}
                        </ul>
                      ) : null}
                      <p className="mt-2 whitespace-pre-line text-sm leading-relaxed text-ink-200">
                        {streamingText === "" ? "Thinking…" : streamingText}
                      </p>
                    </div>
                  </li>
                ) : null}
                {ask.isPending ? (
                  <li className="self-start text-xs text-ink-400">Thinking…</li>
                ) : null}
                <div ref={threadEnd} />
              </ul>
              <div className="mt-3 border-t border-navy-700/70 pt-3">
                <div className="flex items-end gap-2">
                  <input
                    className="flex-1 rounded-lg border border-navy-600 bg-navy-800 px-3.5 py-2.5 text-sm text-ink-100 placeholder:text-ink-500"
                    value={question}
                    onChange={(event) => { setQuestion(event.target.value); }}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") submit();
                    }}
                    placeholder="Ask a business question about your market data…"
                    aria-label="Question"
                  />
                  <button
                    type="button"
                    className="rounded-lg border border-gold-500/40 bg-gold-500/10 px-4 py-2.5 text-sm font-medium text-gold-300 transition hover:bg-gold-500/20 disabled:opacity-50"
                    onClick={submit}
                    disabled={ask.isPending || streamingText !== null || !question.trim()}
                  >
                    Ask
                  </button>
                </div>
                <p className="mt-1.5 text-[11px] text-ink-500">
                  Enter to ask · answers cite stored evidence
                </p>
              </div>
            </div>
          )}
        </SectionCard>
      </div>

      <RunHistory
        runs={runHistory.data ?? []}
        loading={runHistory.isLoading}
        errorText={runHistory.isError ? messageOf(runHistory.error) : null}
        onOpenConversation={(conversationId) => { setActiveId(conversationId); }}
      />

      {messages.length === 0 && activeId !== null ? (
        <EmptyState
          title="This conversation is empty"
          hint="Ask a question above, or pick a suggested question from a new conversation."
        />
      ) : null}

      <MemoryEditor />
    </div>
  );
}

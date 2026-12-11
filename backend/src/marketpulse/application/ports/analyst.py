"""Ports for the AI Analyst (Phase 12, blueprint §10.6 + §11 + FR-070..076).

The application layer speaks THESE interfaces only:

- :class:`AnalystAgent` — the internal agent interface (§10.6: "hide the
  framework behind an internal AnalystAgent application interface"). Nothing
  above infrastructure knows PydanticAI, HTTP, or provider SDKs.
- :class:`LLMProvider` — §11.6's provider Protocol (generate_structured /
  stream / health_check) with the request/response/chunk/health shapes. The
  provider name, model, and keys come from configuration only.
- :class:`AnalystToolCatalog` — the registry the gateway calls through: one
  executor per allowed tool name, each returning a structured, cited, capped
  result. Implemented against the EXISTING repositories/services.
- :class:`ConversationRepository` / :class:`AgentRunRepository` /
  :class:`WorkspaceMemoryRepository` — persistence for the four §7.4 tables.

Every operation is tenant-scoped by its explicit org id; RLS is the second
layer. Timestamps come from the caller's clock so tests are deterministic.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.analyst import (
    AgentBudgets,
    AgentRunSnapshot,
    ConversationSnapshot,
    MessageSnapshot,
    WorkspaceMemorySnapshot,
)

# --- §11.6's provider Protocol ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LLMRequest:
    """A bounded, tenant-anonymized request to a provider."""

    system_prompt: str
    messages: tuple[dict[str, str], ...]  # [{role, content}] — content is DATA
    response_schema_name: str
    response_schema: dict[str, Any]
    max_output_tokens: int | None
    timeout_seconds: float


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """One provider completion (structured output as a JSON object)."""

    content: dict[str, Any]
    model: str
    token_usage: dict[str, int] | None
    finish_reason: str


@dataclass(frozen=True, slots=True)
class LLMChunk:
    """One streamed piece of a provider completion."""

    delta: str
    finish_reason: str | None


@dataclass(frozen=True, slots=True)
class ProviderHealth:
    """The result of a provider health probe (§11.6)."""

    healthy: bool
    detail: str


class LLMProvider(Protocol):
    """§11.6's internal provider interface (adapters implement this)."""

    name: str
    model: str

    async def generate_structured(self, request: LLMRequest) -> LLMResponse: ...

    def stream(self, request: LLMRequest) -> AsyncIterator[LLMChunk]: ...

    async def health_check(self) -> ProviderHealth: ...


class LLMProviderRegistry(Protocol):
    """Resolve the configured provider by name; report capability per provider."""

    def get(self, name: str) -> LLMProvider: ...

    def capabilities(self, name: str) -> dict[str, Any]: ...


# --- the agent interface (§10.6: hide the framework) --------------------------------


@dataclass(frozen=True, slots=True)
class AgentTurnRequest:
    """Everything one agent turn may see (the §11.2 bounded request)."""

    organization_id: uuid.UUID
    user_id: uuid.UUID
    run_id: uuid.UUID  # the trace id (§11.2 step 2)
    question: str
    history: tuple[dict[str, str], ...]  # prior turns, context ONLY
    workspace_memories: tuple[dict[str, str], ...]  # context, never a source
    budgets: AgentBudgets
    allowlisted_tools: frozenset[str]
    #: v9.7.4: optional live progress sink for the SSE stream. The agent emits
    #: one honest event per REAL tool call (start + end, with ok/rows); None on
    #: every other path, so batch and test callers are untouched.
    progress: Callable[[dict[str, Any]], None] | None = None


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    """One gateway-checked tool call (name, latency, rows, ok)."""

    name: str
    latency_ms: int
    ok: bool
    rows: int | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class AgentTurnResult:
    """What an agent turn produced (schema-validated by the service)."""

    text: str
    status: str  # RunStatus value
    abstention: str | None
    citations: tuple[dict[str, Any], ...]
    confidence: float | None
    tool_calls: tuple[ToolCallRecord, ...]
    limitations: str
    # FR-075 cost accounting: provider-reported token usage when the agent can
    # read it (the LLM agents do; the deterministic stub spends no tokens and
    # leaves None). The service persists whatever lands here, so the run
    # record keeps real cost observability on the LLM path.
    token_usage: dict[str, int] | None = None


class AnalystAgent(Protocol):
    """The internal agent interface — implemented by the deterministic and
    PydanticAI-backed agents; both MUST go through the tool catalog."""

    async def answer(self, request: AgentTurnRequest) -> AgentTurnResult: ...

    @property
    def agent_kind(self) -> str: ...


# --- the tool catalog (what the gateway may execute) --------------------------------


class AnalystToolCatalog(Protocol):
    """Executor registry: §11.3's read tools + Phase 13's create_report_draft."""

    def execute(
        self,
        org_id: uuid.UUID,
        name: str,
        arguments: Mapping[str, Any],
        *,
        ctx: TenantContext | None = None,
    ) -> dict[str, Any]:
        """Run one allowlisted tool; return its structured output.

        ``ctx`` carries the authenticated :class:`~marketpulse.core.tenancy.
        TenantContext` for tools that need the real actor (the Phase 13 write
        tool); read-only tools ignore it. Raises
        :class:`marketpulse.domain.analyst.AnalystError` for unknown arguments
        and :class:`KeyError`-free lookup failures handled upstream.
        """

    def arg_limits(self, name: str) -> dict[str, int]:
        """The per-argument bounds the gateway validates (query chars, etc.)."""

    def known_tools(self) -> frozenset[str]:
        """The tool names this catalog can actually execute (registry check)."""


# --- persistence ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConversationCreate:
    """The input for a new conversation."""

    user_id: uuid.UUID
    title: str


class ConversationRepository(Protocol):
    """Workspace-scoped conversation + message persistence."""

    def create(
        self, org_id: uuid.UUID, spec: ConversationCreate, *, at: datetime
    ) -> ConversationSnapshot: ...

    def get(self, conversation_id: uuid.UUID, org_id: uuid.UUID) -> ConversationSnapshot | None: ...

    def delete(self, conversation_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        """Remove a conversation and (cascade) its messages/runs; False when absent."""

    def list(
        self,
        org_id: uuid.UUID,
        *,
        user_id: uuid.UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[ConversationSnapshot]:
        """Newest-first (§7.5)."""

    def touch(self, conversation_id: uuid.UUID, org_id: uuid.UUID, *, at: datetime) -> bool: ...

    def add_message(
        self,
        org_id: uuid.UUID,
        conversation_id: uuid.UUID,
        *,
        role: str,
        content: str,
        run_id: uuid.UUID | None,
        citations: Sequence[dict[str, Any]],
        abstention: str | None,
        at: datetime,
    ) -> MessageSnapshot: ...

    def messages(
        self, org_id: uuid.UUID, conversation_id: uuid.UUID, *, limit: int = 200
    ) -> Sequence[MessageSnapshot]: ...


class AgentRunRepository(Protocol):
    """The FR-075 record."""

    def create(self, snapshot: AgentRunSnapshot) -> AgentRunSnapshot: ...

    def get(self, run_id: uuid.UUID, org_id: uuid.UUID) -> AgentRunSnapshot | None: ...

    def list(
        self, org_id: uuid.UUID, *, limit: int = 100, offset: int = 0
    ) -> Sequence[AgentRunSnapshot]:
        """Newest-first run history, scoped to one organization."""
        ...

    def count_since(self, org_id: uuid.UUID, since: datetime) -> int:
        """Runs recorded for the org since ``since`` (Phase 13's quota input)."""


class WorkspaceMemoryRepository(Protocol):
    """§11.7's fifth memory layer: structured, visible, editable, deletable."""

    def list(self, org_id: uuid.UUID) -> list[WorkspaceMemorySnapshot]: ...

    def upsert(
        self,
        org_id: uuid.UUID,
        *,
        author_user_id: uuid.UUID,
        key: str,
        content: str,
        provenance: str,
        at: datetime,
    ) -> WorkspaceMemorySnapshot: ...

    def delete(self, org_id: uuid.UUID, key: str) -> bool:
        """The "forget this memory" behavior (§11.7)."""

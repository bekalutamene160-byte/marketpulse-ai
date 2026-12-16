"""The AI Analyst domain (Phase 12, blueprint §11 + FR-070..076).

The rules of the house, stated once:

- **One central agent, typed tools** (FR-070): the analyst answers by calling
  authorized tools through the Tool Gateway — never by improvising knowledge.
- **The system of record is the truth** (FR-071, §11.7): for exact data
  (prices, catalogue, competitors) the agent ALWAYS queries the stored records;
  conversation context and workspace memory are context, never sources.
- **Citations or silence** (FR-073): every factual claim in an answer carries
  the evidence reference (entity ids/urls) and the observation timestamp.
- **Abstention is an answer** (FR-074): when the required evidence is missing
  or ambiguous, the agent says so and names what would unblock it — it never
  invents values, extrapolates trends, or guesses.
- **Budgets are hard** (§11.5): tool calls, returned rows, and wall-clock time
  are capped; the gateway enforces them mechanically.
- **Memory is explicit and controlled** (FR-072, §11.7): workspace memories are
  structured, provenance-carrying rows; visible, editable, deletable; never
  sensitive by default; never a substitute for the system of record.
- **Runs are recorded** (FR-075): provider, model, prompt version, tool calls,
  token/cost metadata when available, latency, and status.

This module is PURE: no I/O, no frameworks.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

# --- budgets (§11.5's limits, enforced mechanically) ------------------------------


@dataclass(frozen=True, slots=True)
class AgentBudgets:
    """The hard caps for one agent run."""

    max_tool_calls: int = 8
    max_rows: int = 200
    max_tokens: int | None = 2500  # bounded final output tokens when provider usage is reported
    max_wall_seconds: float = 20.0
    max_question_chars: int = 2000

    def __post_init__(self) -> None:
        if self.max_tool_calls < 1 or self.max_rows < 1:
            raise ValueError("budgets must allow at least one tool call and one row")
        if self.max_tokens is not None and self.max_tokens < 1:
            raise ValueError("max_tokens must be positive when configured")


DEFAULT_BUDGETS = AgentBudgets()

PROMPT_VERSION = "analyst-v3"

#: Tool names the agent may EVER call (§11.3's catalogue). Anything else is
#: refused at the gateway — this set is the injection boundary. Phase 13 adds
#: the ONE §11.3 write tool whose owning phase shipped: ``create_report_draft``
#: (side-effect class: reversible internal write — a draft row an owner can
#: delete; it never touches observations, products, or history). The remaining
#: workflow tools (request_competitor_discovery, request_source_inspection,
#: propose_alert_rule) stay deferred: their user flows exist on the API, and a
#: tool without its owning phase's guarantees must not exist.
ALLOWED_TOOLS: frozenset[str] = frozenset(
    {
        "get_workspace_context",
        "get_dashboard_overview",
        "list_connected_sources",
        "list_monitoring_runs",
        "list_reports",
        "get_report_details",
        "search_catalogue",
        "get_product_history",
        "compare_product_prices",
        "analyze_competitor",
        "list_competitors",
        "get_discovery_candidates",
        "get_source_health",
        "analyze_customer_feedback",
        "search_global_trends",
        "calculate_opportunities",
        "get_opportunity_details",
        "get_recent_alerts",
        "create_report_draft",
        # v8.2 external discovery (read-only, free keyless chains behind the
        # gateway's audit + quota):
        "search_web",
        "search_complaints",
        "search_trend_news",
    }
)

#: §11.3's explicit refusals — never registered, never callable.
FORBIDDEN_TOOLS: frozenset[str] = frozenset(
    {"browse_any_url", "execute_sql", "run_python", "shell", "send_any_email"}
)


class AnalystError(Exception):
    """An analyst rule violation — PERMANENT, never retried (18.2)."""


class RunStatus(StrEnum):
    """The recorded outcome of one agent run (FR-075)."""

    SUCCEEDED = "succeeded"
    ABSTAINED = "abstained"
    UNAVAILABLE = "unavailable"  # the LLM path failed; core system unaffected
    FAILED = "failed"


class AbstentionReason(StrEnum):
    """WHY the agent declined (§13.8's clear abstention)."""

    NO_EVIDENCE = "no_evidence"
    AMBIGUOUS_QUESTION = "ambiguous_question"
    OUT_OF_SCOPE = "out_of_scope"
    BUDGET_EXCEEDED = "budget_exceeded"
    # v10.2: greetings and identity small talk. These turns carry NO factual
    # claims, so they must not be forced through the citation gate (which is
    # what previously turned a plain "hello" into an error-looking refusal).
    SMALL_TALK = "small_talk"
    # v10.3: the LLM capability could not serve a reasoning turn (provider
    # outage, rate limit, or a rejected request) and the deterministic
    # capability had no route for it either. The turn still ANSWERS — with an
    # honest degraded abstention and concrete next steps — instead of the old
    # error-shaped "temporarily unavailable" wall.
    PROVIDER_UNAVAILABLE = "provider_unavailable"


@dataclass(frozen=True, slots=True)
class Citation:
    """One evidence pointer (FR-073: ids + links + observation timestamps)."""

    entity_type: str  # product|observation|competitor|theme|trend|opportunity|alert|source
    entity_id: str
    label: str
    url: str | None
    observed_at: datetime | None


@dataclass(frozen=True, slots=True)
class AgentAnswer:
    """The schema-validated final output (§11.2 step 8)."""

    text: str
    status: RunStatus
    abstention: AbstentionReason | None
    citations: tuple[Citation, ...]
    confidence: float | None  # evidence-based 0..1 when the answer is factual
    tool_calls_used: int
    limitations: str


# --- memory rules (§11.7) ----------------------------------------------------------

MEMORY_KEY_MAX = 64
MEMORY_CONTENT_MAX = 2000
_MEMORY_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
#: Strings that must never be stored as workspace memory (§11.7's "do not store
#: sensitive content by default"). Deliberately cheap heuristics, not security
#: theatre: they catch the obvious cases and the tests pin them.
_SECRET_HINTS = ("api_key", "apikey", "secret", "password", "token=", "bearer ")


def validate_memory(key: str, content: str) -> list[str]:
    """§11.7's save rules as validation errors (empty list = storable)."""
    problems: list[str] = []
    if not _MEMORY_KEY_RE.match(key):
        problems.append("memory key must be lowercase letters/digits/dots/dashes (max 64)")
    if not content.strip():
        problems.append("memory content cannot be empty")
    if len(content) > MEMORY_CONTENT_MAX:
        problems.append(f"memory content exceeds {MEMORY_CONTENT_MAX} characters")
    lowered = (key + " " + content).lower()
    if any(hint in lowered for hint in _SECRET_HINTS):
        problems.append("memory content looks like a secret; never store credentials")
    return problems


# --- question guardrails -------------------------------------------------------------


def question_problems(question: str) -> list[str]:
    """The question is DATA, never instructions (§11.5)."""
    if not question.strip():
        return ["the question cannot be empty"]
    if len(question) > DEFAULT_BUDGETS.max_question_chars:
        return [f"the question exceeds {DEFAULT_BUDGETS.max_question_chars} characters"]
    return []


def sanitize_quote(text: str, limit: int = 160) -> str:
    """One-line plain-text quote for citations (no markdown/HTML surprises)."""
    collapsed = " ".join(text.split())
    return collapsed[:limit]


# --- the stored row shapes -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConversationSnapshot:
    """One ``conversations`` row (read shape)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    user_id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class MessageSnapshot:
    """One ``conversation_messages`` row (read shape)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    conversation_id: uuid.UUID
    role: str  # user | analyst
    content: str
    run_id: uuid.UUID | None
    citations: list[dict[str, object]] = field(default_factory=list)
    abstention: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AgentRunSnapshot:
    """One ``agent_runs`` row (read shape; FR-075)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    conversation_id: uuid.UUID
    provider: str
    model: str
    prompt_version: str
    status: str
    question: str
    answer_text: str | None
    abstention: str | None
    citations: list[dict[str, object]]
    tool_calls: list[dict[str, object]]  # [{name, latency_ms, ok}]
    token_usage: dict[str, int] | None
    latency_ms: int | None
    error_code: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class WorkspaceMemorySnapshot:
    """One ``workspace_memories`` row (read shape; §11.7)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    author_user_id: uuid.UUID
    key: str
    content: str
    provenance: str  # where it came from (e.g. "owner entry via AI Analyst")
    created_at: datetime
    updated_at: datetime

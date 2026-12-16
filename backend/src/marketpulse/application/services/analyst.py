"""The AI Analyst use cases (Phase 12, blueprint §11.2's execution pattern).

``AnalystService`` orchestrates one turn exactly as §11.2 orders it:

1. Authenticate + resolve org/workspace server-side (the caller's context).
2. Create the ``agent_run`` (provider/model/prompt version/budgets; trace = run id).
3. Load ONLY the bounded context: the recent conversation turns and the
   workspace memories — both are CONTEXT, never sources (FR-071).
4. Send the bounded request to the configured ``AnalystAgent``.
5-7. The agent's tool calls pass the Tool Gateway (§11.4) and read the system
     of record with freshness/evidence/limitations attached.
8. The final output is schema-validated (grounding check: a factual answer
   MUST carry citations; an abstention MUST carry its reason) and stored with
   the conversation.
9. Budgets + usage recorded (FR-075: provider, model, prompt version, tool
   calls, token usage when available, latency, status).
10. The LLM path never blocks the core: a provider failure yields an
    ``unavailable`` run + a user-facing "AI Analyst temporarily unavailable"
    message while everything else keeps working (ADR-018).

Conversations and workspace memories are the §11.7 rules: workspace-scoped,
messages persisted with citations, memories explicit/visible/editable/deletable,
never sensitive, never a substitute for the system of record.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from marketpulse.application.ports.analyst import (
    AgentRunRepository,
    AgentTurnRequest,
    AgentTurnResult,
    AnalystAgent,
    ConversationCreate,
    ConversationRepository,
    WorkspaceMemoryRepository,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.tool_gateway import ToolGateway
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.analyst import (
    DEFAULT_BUDGETS,
    PROMPT_VERSION,
    AgentBudgets,
    AgentRunSnapshot,
    Citation,
    ConversationSnapshot,
    MessageSnapshot,
    RunStatus,
    WorkspaceMemorySnapshot,
    question_problems,
    validate_memory,
)
from marketpulse.domain.audit import AuditAction

UNAVAILABLE_TEXT = (
    "I could not complete this turn — the AI reasoning engine is briefly "
    "unavailable (rate limits or a provider restart; this usually clears within "
    "a minute). Nothing in your workspace was affected: dashboards, sources, and "
    "collection keep working. Try again in a moment, or ask a direct question "
    "such as \u201cWhich competitors are registered?\u201d that I answer instantly from "
    "your own data."
)

#: v8.3: the provider's OWN reason, surfaced instead of a bare "unavailable".
#: The owner's v8.2 outage showed bare 400/429 lines with no detail; a rate
#: limit and a rejected request need different actions, so say which.
_PROVIDER_REASONS = {
    "ProviderRateLimited": (
        "rate limited by the LLM provider (too many requests in a minute on "
        "the free tier) — wait a few seconds and try again, or open fewer "
        "analyst tabs at once"
    ),
    "ProviderRejectedRequest": (
        "the LLM provider rejected the request (see the API log for the provider's own error body)"
    ),
    "ProviderInvalidAnswer": ("the LLM provider returned an answer that failed validation"),
}

_logger = logging.getLogger(__name__)


class AnalystService:
    """One central Market Intelligence Agent (FR-070), with guardrails."""

    def __init__(
        self,
        *,
        agent: AnalystAgent,
        conversations: ConversationRepository,
        runs: AgentRunRepository,
        memories: WorkspaceMemoryRepository,
        audit: AuditService,
        clock: Clock,
        provider_name: str = "stub",
        model_name: str = "deterministic-stub",
        budgets: AgentBudgets | None = None,
        daily_run_quota: int | None = None,
        rescue_agent: AnalystAgent | None = None,
    ) -> None:
        self._agent = agent
        self._conversations = conversations
        self._runs = runs
        self._memories = memories
        self._audit = audit
        self._clock = clock
        self._provider = provider_name
        self._model = model_name
        self._budgets = budgets or DEFAULT_BUDGETS
        # v10.3: the deterministic rescue capability (the owner's "no more
        # guessing" directive). When the LLM's answer fails the grounding
        # check even after the corrective retry, this agent — the deterministic
        # router — gets one honest shot at the question so the turn ends in a
        # real, cited answer instead of the old ANALYST_NOT_GROUNDED wall.
        # None (default) keeps the exact pre-v10.3 behavior.
        self._rescue_agent = rescue_agent
        # Phase 13 (§11.4 check 7): the optional per-org daily run quota. None
        # (the shipped default) means unlimited — a cost-control option, never
        # a silent behavior change.
        self._daily_run_quota = daily_run_quota

    def describe(self) -> dict[str, str]:
        """What the analyst is and is not (§11.6's honesty, on the wire).

        v9.5: ``mode`` makes the LLM-vs-deterministic state explicit on the
        wire (the frontend hero banner keys off it) — ``llm`` when a real
        provider agent answers, ``deterministic`` for the zero-key fallback.
        v9.7.6: ``hybrid`` when both capabilities route per task (deterministic
        lookups + LLM reasoning with a deterministic safety net).
        """
        kind = self._agent.agent_kind
        mode = {
            "deterministic": "deterministic",
            "hybrid": "hybrid",
        }.get(kind, "llm")
        return {
            "agent_kind": kind,
            "mode": mode,
            "provider": self._provider,
            "model": self._model,
            "prompt_version": PROMPT_VERSION,
            "limitations": (
                "Answers are composed only from cited stored records. The agent "
                "cannot browse arbitrary URLs or use unapproved tools. Approved public-search "
                "tools may return external discovery leads, which are not proof of local demand. "
                "It cannot run code, reach other tenants' data, or claim profitability. "
                "Exact workspace data always comes from the system of record."
            ),
        }

    @staticmethod
    def _require_user(ctx: TenantContext) -> uuid.UUID:
        """The analyst needs an authenticated member (§11.4 check 1)."""
        if ctx.user_id is None:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The analyst requires an authenticated member context.",
                status_code=403,
                diagnostic="ANALYST_ACTOR_MISSING",
            )
        return ctx.user_id

    def _enforce_daily_quota(self, ctx: TenantContext) -> None:
        """§11.4 check 7 (Phase 13): the optional daily run quota, honest refusal.

        The count covers EVERY run recorded today (succeeded, abstained, and
        failed alike) — a spent provider call is spent regardless of outcome.
        Unlimited when no quota is configured (the shipped default).
        """
        if self._daily_run_quota is None:
            return
        now = self._clock.utcnow()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        used = self._runs.count_since(ctx.organization_id, day_start)
        if used >= self._daily_run_quota:
            raise AppError(
                ErrorCode.RATE_LIMITED,
                "The workspace reached today's AI Analyst question quota. "
                "Try again tomorrow or ask the owner to raise the limit.",
                status_code=429,
                diagnostic="ANALYST_DAILY_QUOTA_EXCEEDED",
            )

    # --- the ask flow (§11.2) ---------------------------------------------------

    async def ask(
        self,
        ctx: TenantContext,
        *,
        conversation_id: uuid.UUID,
        question: str,
        role: str = "member",
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[MessageSnapshot, AgentRunSnapshot]:
        """One bounded agent turn, persisted and audited.

        ``progress`` (v9.7.4) optionally receives one honest event per REAL
        tool call (start + end) so the SSE stream can show the analyst
        searching while the pipeline runs; every other caller passes None.
        """
        problems = question_problems(question)
        if problems:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "; ".join(problems),
                status_code=422,
                diagnostic="ANALYST_QUESTION_INVALID",
            )
        user_id = self._require_user(ctx)
        conversation = self._conversations.get(conversation_id, ctx.organization_id)
        if conversation is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The conversation does not exist for this organization.",
                status_code=404,
                diagnostic=f"CONVERSATION_NOT_FOUND: {conversation_id}",
            )
        self._enforce_daily_quota(ctx)
        now = self._clock.utcnow()

        # step 3: bounded context (recent turns + memories; context, not sources)
        history = [
            {"role": message.role, "content": message.content[:500]}
            for message in self._conversations.messages(
                ctx.organization_id, conversation_id, limit=10
            )
        ]
        memories = [
            {"key": memory.key, "content": memory.content[:500]}
            for memory in self._memories.list(ctx.organization_id)
        ][:20]

        _user_message = self._conversations.add_message(
            ctx.organization_id,
            conversation_id,
            role="user",
            content=question,
            run_id=None,
            citations=[],
            abstention=None,
            at=now,
        )

        # steps 4-7 happen inside the agent; the gateway guards every tool call
        started = self._clock.utcnow()
        try:
            turn = await self._agent.answer(
                AgentTurnRequest(
                    run_id=uuid.uuid4(),
                    organization_id=ctx.organization_id,
                    user_id=user_id,
                    question=question,
                    history=tuple(history),
                    workspace_memories=tuple(memories),
                    budgets=self._budgets,
                    allowlisted_tools=frozenset(),  # the gateway owns the allowlist
                    progress=progress,
                )
            )
        except Exception as error:  # noqa: BLE001 - the ADR-018 boundary
            # ANY agent failure (provider outage, unexpected bug) takes the
            # honest unavailable path: record it, tell the user, keep the core
            # system running. The error class lands in the run record.
            error_name = type(error).__name__[:60]
            reason = _PROVIDER_REASONS.get(type(error).__name__)
            unavailable_text = (
                UNAVAILABLE_TEXT
                if reason is None
                else f"The AI Analyst could not answer this turn: {reason}"
            )
            turn_run = AgentRunSnapshot(
                id=uuid.uuid4(),
                organization_id=ctx.organization_id,
                conversation_id=conversation_id,
                provider=self._provider,
                model=self._model,
                prompt_version=PROMPT_VERSION,
                status=RunStatus.UNAVAILABLE.value,
                question=question,
                answer_text=unavailable_text,
                abstention=None,
                citations=[],
                tool_calls=[],
                token_usage=None,
                latency_ms=self._latency_ms(started),
                error_code=error_name,
                created_at=now,
            )
            run = self._runs.create(turn_run)
            answer_message = self._conversations.add_message(
                ctx.organization_id,
                conversation_id,
                role="analyst",
                content=unavailable_text,
                run_id=run.id,
                citations=[],
                abstention=None,
                at=self._clock.utcnow(),
            )
            self._touch(conversation_id, ctx.organization_id)
            self._audit.record(
                ctx=ctx,
                action=AuditAction.ANALYST_QUESTION_ASKED,
                entity_type="agent_runs",
                entity_id=run.id,
                metadata={"status": run.status, "error_code": run.error_code},
            )
            return answer_message, run

        # step 8: schema/grounding validation before anything is stored.
        # v9: an ungrounded LLM answer is a MODEL-COMPLIANCE problem, not an
        # API error — the owner saw a red "API problem" banner on EVERY turn
        # the model forgot its citations. One corrective retry is allowed;
        # if the model still cannot comply, the turn lands as an HONEST
        # stored failure (never a 500, never an ungrounded answer).
        problems = self._grounding_problems(turn)
        if problems:
            correction = (
                question + "\n\n[SYSTEM CORRECTION] Your previous answer failed the grounding "
                "check: " + "; ".join(problems) + ". You MUST call the allowed tools to "
                "gather evidence and return citations referencing that evidence, or "
                "explicitly abstain with a reason. Never state exact data without a "
                "citation."
            )
            retry_turn: AgentTurnResult | None = None
            try:
                retry_turn = await self._agent.answer(
                    AgentTurnRequest(
                        run_id=uuid.uuid4(),
                        organization_id=ctx.organization_id,
                        user_id=user_id,
                        question=correction,
                        history=tuple(history),
                        workspace_memories=tuple(memories),
                        budgets=self._budgets,
                        allowlisted_tools=frozenset(),
                        progress=progress,
                    )
                )
            except Exception as retry_error:  # noqa: BLE001 - retry failure = the unavailable path
                # v9.7.3: the retry's own failure was silently discarded, so a
                # provider outage behind the corrective retry surfaced only as
                # the generic "not grounded" text. Log the real error (the run
                # record keeps its honest generic text) before moving on.
                _logger.warning(
                    "analyst grounding-retry failed (org %s): %s: %.200s",
                    ctx.organization_id,
                    type(retry_error).__name__,
                    str(retry_error),
                )
                retry_turn = None
            if retry_turn is not None and not self._grounding_problems(retry_turn):
                turn = dataclasses.replace(
                    retry_turn,
                    tool_calls=tuple(turn.tool_calls) + tuple(retry_turn.tool_calls),
                    limitations=(
                        (retry_turn.limitations + " " if retry_turn.limitations else "")
                        + "grounded on the corrective retry"
                    ),
                )
                problems = []
        if problems and self._rescue_agent is not None:
            # v10.3: the reasoning engine could not produce a citable answer,
            # but the turn does not die as the old ANALYST_NOT_GROUNDED wall.
            # The deterministic capability gets one honest shot at the same
            # question; when it can answer from the workspace tools, the user
            # gets a REAL answer with citations (or a useful unblock hint).
            try:
                rescue_candidate = await self._rescue_agent.answer(
                    AgentTurnRequest(
                        run_id=uuid.uuid4(),
                        organization_id=ctx.organization_id,
                        user_id=user_id,
                        question=question,
                        history=tuple(history),
                        workspace_memories=tuple(memories),
                        budgets=self._budgets,
                        allowlisted_tools=frozenset(),
                        progress=progress,
                    )
                )
            except Exception as rescue_error:  # noqa: BLE001 - the rescue must never break a turn
                _logger.warning(
                    "analyst deterministic rescue failed (org %s): %s: %.200s",
                    ctx.organization_id,
                    type(rescue_error).__name__,
                    str(rescue_error),
                )
                rescue_candidate = None
            if rescue_candidate is not None and not self._grounding_problems(rescue_candidate):
                turn = dataclasses.replace(
                    rescue_candidate,
                    tool_calls=tuple(turn.tool_calls) + tuple(rescue_candidate.tool_calls),
                    limitations=(
                        (rescue_candidate.limitations + " " if rescue_candidate.limitations else "")
                        + "answered by the deterministic capability after the reasoning "
                        "engine could not produce a fully cited answer"
                    ),
                )
                problems = []
        if problems:
            grounded_failure_text = (
                "I could not verify a cited answer for this question this time, so I will "
                "not present unverified claims. Your data is unaffected. The most reliable "
                "next steps: name the product, competitor, or topic directly (e.g. \u201cWhy "
                "is Competitor X cheaper on my <product>?\u201d), ask for a trend instead of "
                "an exact figure, or retry in a moment — the reasoning engine answers most "
                "questions on a second try."
            )
            failure_run = self._runs.create(
                AgentRunSnapshot(
                    id=uuid.uuid4(),
                    organization_id=ctx.organization_id,
                    conversation_id=conversation_id,
                    provider=self._provider,
                    model=self._model,
                    prompt_version=PROMPT_VERSION,
                    status=RunStatus.FAILED.value,
                    question=question,
                    answer_text=grounded_failure_text,
                    abstention=None,
                    citations=[],
                    tool_calls=[
                        {
                            "name": call.name,
                            "latency_ms": call.latency_ms,
                            "ok": call.ok,
                            "rows": call.rows,
                            "error": call.error,
                        }
                        for call in turn.tool_calls
                    ],
                    token_usage=None,
                    latency_ms=self._latency_ms(started),
                    error_code="ANALYST_NOT_GROUNDED",
                    created_at=now,
                )
            )
            failure_message = self._conversations.add_message(
                ctx.organization_id,
                conversation_id,
                role="analyst",
                content=grounded_failure_text,
                run_id=failure_run.id,
                citations=[],
                abstention=None,
                at=self._clock.utcnow(),
            )
            self._touch(conversation_id, ctx.organization_id)
            self._audit.record(
                ctx=ctx,
                action=AuditAction.ANALYST_QUESTION_ASKED,
                entity_type="agent_runs",
                entity_id=failure_run.id,
                metadata={"status": "failed", "error_code": "ANALYST_NOT_GROUNDED"},
            )
            return failure_message, failure_run

        # step 9: the FR-075 record. Token usage now comes from the agent
        # itself: the LLM agents report the provider's usage, the
        # deterministic stub spends no tokens and returns None — either way
        # the run record carries the real cost, not a hardcoded None.
        latency_ms = self._latency_ms(started)
        token_usage = turn.token_usage
        run = self._runs.create(
            AgentRunSnapshot(
                id=uuid.uuid4(),
                organization_id=ctx.organization_id,
                conversation_id=conversation_id,
                provider=self._provider,
                model=self._model,
                prompt_version=PROMPT_VERSION,
                status=turn.status,
                question=question,
                answer_text=turn.text,
                abstention=turn.abstention,
                citations=[dict(item) for item in turn.citations],
                tool_calls=[
                    {
                        "name": call.name,
                        "latency_ms": call.latency_ms,
                        "ok": call.ok,
                        "rows": call.rows,
                        "error": call.error,
                    }
                    for call in turn.tool_calls
                ],
                token_usage=token_usage,
                latency_ms=latency_ms,
                error_code=None,
                created_at=now,
            )
        )
        answer_message = self._conversations.add_message(
            ctx.organization_id,
            conversation_id,
            role="analyst",
            content=turn.text,
            run_id=run.id,
            citations=[dict(item) for item in turn.citations],
            abstention=turn.abstention,
            at=self._clock.utcnow(),
        )
        self._touch(conversation_id, ctx.organization_id)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.ANALYST_QUESTION_ASKED,
            entity_type="agent_runs",
            entity_id=run.id,
            metadata={
                "status": run.status,
                "tool_calls": len(run.tool_calls),
                "abstention": run.abstention,
            },
        )
        return answer_message, run

    # --- conversations -----------------------------------------------------------

    def create_conversation(
        self, ctx: TenantContext, *, title: str | None = None
    ) -> ConversationSnapshot:
        user_id = self._require_user(ctx)
        snapshot = self._conversations.create(
            ctx.organization_id,
            ConversationCreate(
                user_id=user_id,
                title=(title or "New conversation")[:200],
            ),
            at=self._clock.utcnow(),
        )
        return snapshot

    def list_conversations(
        self, ctx: TenantContext, *, limit: int = 100, offset: int = 0
    ) -> Sequence[ConversationSnapshot]:
        return self._conversations.list(ctx.organization_id, limit=limit, offset=offset)

    def get_conversation(
        self, ctx: TenantContext, conversation_id: uuid.UUID
    ) -> tuple[ConversationSnapshot, Sequence[MessageSnapshot]]:
        self._require_user(ctx)
        conversation = self._conversations.get(conversation_id, ctx.organization_id)
        if conversation is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The conversation does not exist for this organization.",
                status_code=404,
                diagnostic=f"CONVERSATION_NOT_FOUND: {conversation_id}",
            )
        return conversation, self._conversations.messages(ctx.organization_id, conversation_id)

    def delete_conversation(self, ctx: TenantContext, conversation_id: uuid.UUID) -> None:
        """v9.2: remove a chat and its whole thread (owner request).

        Messages/agent_runs cascade on the FK; the delete is org-scoped so one
        workspace can never remove another's history.
        """
        self._require_user(ctx)
        deleted = self._conversations.delete(conversation_id, ctx.organization_id)
        if not deleted:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The conversation does not exist for this organization.",
                status_code=404,
                diagnostic=f"CONVERSATION_NOT_FOUND: {conversation_id}",
            )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.ANALYST_CONVERSATION_DELETED,
            entity_type="analyst_conversations",
            entity_id=conversation_id,
        )

    def list_runs(
        self, ctx: TenantContext, *, limit: int = 50, offset: int = 0
    ) -> Sequence[AgentRunSnapshot]:
        """Recent AI execution history for the authenticated workspace."""
        self._require_user(ctx)
        return self._runs.list(ctx.organization_id, limit=limit, offset=offset)

    def get_run(self, ctx: TenantContext, run_id: uuid.UUID) -> AgentRunSnapshot:
        run = self._runs.get(run_id, ctx.organization_id)
        if run is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The run does not exist for this organization.",
                status_code=404,
                diagnostic=f"RUN_NOT_FOUND: {run_id}",
            )
        return run

    # --- workspace memory (§11.7) --------------------------------------------------

    def list_memories(self, ctx: TenantContext) -> list[WorkspaceMemorySnapshot]:
        return self._memories.list(ctx.organization_id)

    def set_memory(self, ctx: TenantContext, *, key: str, content: str) -> WorkspaceMemorySnapshot:
        problems = validate_memory(key, content)
        if problems:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "; ".join(problems),
                status_code=422,
                diagnostic="ANALYST_MEMORY_INVALID",
            )
        snapshot = self._memories.upsert(
            ctx.organization_id,
            author_user_id=self._require_user(ctx),
            key=key.strip().lower(),
            content=content.strip(),
            provenance="owner entry via AI Analyst",
            at=self._clock.utcnow(),
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.ANALYST_MEMORY_CHANGED,
            entity_type="workspace_memories",
            entity_id=snapshot.id,
            metadata={"key": snapshot.key, "action": "saved"},
        )
        return snapshot

    def forget_memory(self, ctx: TenantContext, *, key: str) -> None:
        """§11.7's explicit forget/remove behavior; audited."""
        deleted = self._memories.delete(ctx.organization_id, key.strip().lower())
        if not deleted:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "No workspace memory with that key.",
                status_code=404,
                diagnostic=f"MEMORY_NOT_FOUND: {key}",
            )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.ANALYST_MEMORY_CHANGED,
            entity_type="workspace_memories",
            entity_id=ctx.organization_id,
            metadata={"key": key, "action": "deleted"},
        )

    # --- grounding check (step 8) ---------------------------------------------------

    @staticmethod
    def _grounding_problems(turn: object) -> list[str]:
        """FR-073/FR-074 as validation: factual answers MUST cite; abstentions
        MUST carry a reason and MUST NOT carry fabricated confidence."""
        problems: list[str] = []
        status = turn.status  # type: ignore[attr-defined]
        abstention = turn.abstention  # type: ignore[attr-defined]
        citations = turn.citations  # type: ignore[attr-defined]
        confidence = turn.confidence  # type: ignore[attr-defined]
        if status == RunStatus.ABSTAINED.value and not abstention:
            problems.append("abstention without a reason")
        if status == RunStatus.SUCCEEDED.value and not citations:
            problems.append("a factual answer must cite evidence")
        if abstention and confidence is not None:
            problems.append("an abstention must not claim confidence")
        if (
            status == RunStatus.SUCCEEDED.value
            and confidence is not None
            and not (0 <= confidence <= 1)
        ):
            problems.append("confidence must be 0..1")
        for citation in citations or []:
            if not citation.get("entity_type") or not citation.get("entity_id"):
                problems.append("every citation needs an entity type and id")
                break
        return problems

    def _touch(self, conversation_id: uuid.UUID, org_id: uuid.UUID) -> None:
        self._conversations.touch(conversation_id, org_id, at=self._clock.utcnow())

    def _latency_ms(self, started: datetime) -> int:
        ended = self._clock.utcnow()
        return max(0, int((ended - started).total_seconds() * 1000))


_ = (Citation, ToolGateway)  # re-exported vocabulary

"""The AI Analyst API contracts (Phase 12, blueprint §13.8 + §14 + FR-070..076).

The §14 contract verbatim: ``POST /analyst/conversations``,
``GET /analyst/conversations``, ``POST /analyst/conversations/{id}/messages``,
``GET /analyst/runs/{id}`` — plus the conversation detail (messages with their
citations) and the workspace-memory list/update/delete required by §11.7
("visible/editable/deletable"). Asking a question and editing memory require
member/owner roles (viewer is read-only); every write is audited by the
service. The answer carries inline citations (evidence ids + urls +
observation timestamps), the abstention reason when declined, and the run
record (provider/model/prompt version/tool calls/latency/status, FR-075).

Phase 13 operational polish: both ask routes are rate limited per org+user
(§14.2) and the ``.../messages/stream`` variant (§13.8's "streaming answer
output") delivers the SAME grounded pipeline over Server-Sent Events — the
pipeline runs first (all validation and persistence happen exactly once, before
streaming starts), then the stored answer is presented in chunks and closed by
a ``done`` event carrying the full message + run. The capability registry
still says providers do not stream tokens; this is honest presentation
streaming of a completed, persisted answer — never a fake live generation.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from asyncio import sleep as _sleep
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from marketpulse.api.deps import (
    AnalystRateLimiterDep,
    AnalystServiceDep,
    TenantContextDep,
    WriteRoleDep,
    require_write_role,
)
from marketpulse.application.services.analyst import UNAVAILABLE_TEXT
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.domain.analyst import (
    AgentRunSnapshot,
    ConversationSnapshot,
    MessageSnapshot,
    question_problems,
)

router = APIRouter(prefix="/analyst", tags=["analyst"])


class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    user_id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class CitationResponse(BaseModel):
    entity_type: str
    entity_id: str
    label: str
    url: str | None
    observed_at: str | None


class MessageResponse(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    role: str
    content: str
    run_id: uuid.UUID | None
    citations: list[CitationResponse]
    abstention: str | None
    created_at: datetime | None


class ConversationDetailResponse(BaseModel):
    conversation: ConversationResponse
    messages: list[MessageResponse]


class ToolCallResponse(BaseModel):
    name: str
    latency_ms: int
    ok: bool
    rows: int | None
    error: str | None


class RunResponse(BaseModel):
    """The FR-075 record on the wire."""

    id: uuid.UUID
    conversation_id: uuid.UUID
    provider: str
    model: str
    prompt_version: str
    status: str
    question: str
    answer_text: str | None
    abstention: str | None
    citations: list[CitationResponse]
    tool_calls: list[ToolCallResponse]
    token_usage: dict[str, Any] | None
    latency_ms: int | None
    error_code: str | None
    created_at: datetime


class AskResponse(BaseModel):
    message: MessageResponse
    run: RunResponse


class ConversationCreateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class MemoryResponse(BaseModel):
    key: str
    content: str
    provenance: str
    updated_at: datetime


class MemoryUpdateRequest(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    content: str = Field(min_length=1, max_length=2000)


class MemoryDeleteRequest(BaseModel):
    key: str = Field(min_length=1, max_length=64)


class CapabilitiesResponse(BaseModel):
    agent_kind: str
    mode: str  # v9.5: "llm" | "deterministic" — explicit on the wire
    provider: str
    model: str
    prompt_version: str
    limitations: str


@router.post("/conversations", response_model=ConversationResponse)
def create_conversation(
    body: ConversationCreateRequest,
    ctx: TenantContextDep,
    svc: AnalystServiceDep,
    role: WriteRoleDep,
) -> ConversationResponse:
    """§14's POST /analyst/conversations (member+ roles)."""
    require_write_role(role)
    return _conversation(svc.create_conversation(ctx, title=body.title))


@router.get("/conversations", response_model=list[ConversationResponse])
def list_conversations(ctx: TenantContextDep, svc: AnalystServiceDep) -> list[ConversationResponse]:
    """§14's GET /analyst/conversations."""
    return [_conversation(row) for row in svc.list_conversations(ctx)]


@router.get("/capabilities", response_model=CapabilitiesResponse)
def capabilities(ctx: TenantContextDep, svc: AnalystServiceDep) -> CapabilitiesResponse:
    """What the analyst is and is not (§11.6's honesty on the wire)."""
    info = svc.describe()
    return CapabilitiesResponse(**info)


@router.get("/memories", response_model=list[MemoryResponse])
def list_memories(ctx: TenantContextDep, svc: AnalystServiceDep) -> list[MemoryResponse]:
    """§11.7: workspace memories are visible to members."""
    return [
        MemoryResponse(
            key=row.key,
            content=row.content,
            provenance=row.provenance,
            updated_at=row.updated_at,
        )
        for row in svc.list_memories(ctx)
    ]


@router.get("/runs", response_model=list[RunResponse])
def list_runs(
    ctx: TenantContextDep,
    svc: AnalystServiceDep,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> list[RunResponse]:
    """Recent execution history (FR-075), newest first and tenant scoped."""
    return [_run(row) for row in svc.list_runs(ctx, limit=limit, offset=offset)]


@router.get("/runs/{run_id}", response_model=RunResponse)
def get_run(run_id: uuid.UUID, ctx: TenantContextDep, svc: AnalystServiceDep) -> RunResponse:
    """§14's GET /analyst/runs/{id}."""
    return _run(svc.get_run(ctx, run_id))


@router.get("/conversations/{conversation_id}", response_model=ConversationDetailResponse)
def get_conversation(
    conversation_id: uuid.UUID, ctx: TenantContextDep, svc: AnalystServiceDep
) -> ConversationDetailResponse:
    """The thread with its messages (citations included)."""
    conversation, messages = svc.get_conversation(ctx, conversation_id)
    return ConversationDetailResponse(
        conversation=_conversation(conversation),
        messages=[_message(row) for row in messages],
    )


@router.post("/conversations/{conversation_id}/messages", response_model=AskResponse)
async def ask(
    conversation_id: uuid.UUID,
    body: AskRequest,
    ctx: TenantContextDep,
    svc: AnalystServiceDep,
    role: WriteRoleDep,
    limiter: AnalystRateLimiterDep,
) -> AskResponse:
    """§14's POST /analyst/conversations/{id}/messages — one bounded agent turn."""
    require_write_role(role)
    _enforce_analyst_rate_limit(limiter, ctx)
    message, run = await svc.ask(ctx, conversation_id=conversation_id, question=body.question)
    return AskResponse(message=_message(message), run=_run(run))


@router.post("/conversations/{conversation_id}/messages/stream")
async def ask_stream(
    conversation_id: uuid.UUID,
    body: AskRequest,
    ctx: TenantContextDep,
    svc: AnalystServiceDep,
    role: WriteRoleDep,
    limiter: AnalystRateLimiterDep,
) -> StreamingResponse:
    """§13.8's streaming answer output over SSE — now with LIVE progress.

    v9.7.4: the owner could not see the analyst searching — the old endpoint
    ran the whole 20-33 s pipeline BEFORE the stream opened and then flushed
    every delta at once. The pipeline is still exactly the non-streaming one
    (all validation, grounding checks, persistence and audit happen exactly
    once), but it now RUNS INSIDE the stream: each REAL tool call emits a
    ``progress`` event while it executes, the validated answer is presented
    as paced ``delta`` events, and a ``done`` event closes with the full
    message + run. The capability registry still says providers do not
    stream tokens: tool events are real execution events, never fake live
    generation.
    """
    require_write_role(role)
    _enforce_analyst_rate_limit(limiter, ctx)
    # Cheap pre-flight mirrors ask()'s own raising paths so the classic HTTP
    # error codes (404/422) still arrive BEFORE the stream opens.
    problems = question_problems(body.question)
    if problems:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "; ".join(problems),
            status_code=422,
            diagnostic="ANALYST_QUESTION_INVALID",
        )
    svc.get_conversation(ctx, conversation_id)  # raises the 404 before streaming

    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    def _progress(event: dict[str, Any]) -> None:
        # _exec_tool runs on this same event loop, so put_nowait is safe and
        # never blocks the pipeline.
        queue.put_nowait(event)

    async def events() -> AsyncIterator[str]:
        yield f"event: start\ndata: {json.dumps({'conversation_id': str(conversation_id)})}\n\n"
        ask_task = asyncio.create_task(
            svc.ask(
                ctx,
                conversation_id=conversation_id,
                question=body.question,
                progress=_progress,
            )
        )
        while True:
            drained = False
            while not queue.empty():
                yield f"event: progress\ndata: {json.dumps(queue.get_nowait())}\n\n"
                drained = True
            if ask_task.done():
                if drained:
                    continue  # one more pass: an event may queue right before completion
                break
            await _sleep(0.1)
        try:
            message, run = ask_task.result()
        except AppError as error:
            yield (
                "event: error\ndata: "
                + json.dumps(
                    {
                        "code": getattr(error.code, "value", str(error.code)),
                        "message": getattr(error, "message", str(error)),
                    }
                )
                + "\n\n"
            )
            return
        except Exception:  # noqa: BLE001 - the SSE contract: an event, not a dead connection
            yield (
                "event: error\ndata: "
                + json.dumps(
                    {
                        "code": "ANALYST_STREAM_FAILED",
                        "message": "The analyst failed unexpectedly. Please try again.",
                    }
                )
                + "\n\n"
            )
            return
        payload = AskResponse(message=_message(message), run=_run(run))
        text = message.content
        chunks = [text[i : i + 64] for i in range(0, len(text), 64)]
        for chunk in chunks:
            yield f"event: delta\ndata: {json.dumps({'text': chunk})}\n\n"
            await _sleep(0.025)  # gentle pacing so the answer visibly types out
        yield f"event: done\ndata: {payload.model_dump_json()}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _enforce_analyst_rate_limit(limiter: Any, ctx: TenantContextDep) -> None:
    """§14.2 on the agent routes: per org+user fixed window (Phase 13)."""
    key = f"analyst:{ctx.organization_id}:{ctx.user_id}"
    if not limiter.hit(key, now=time.time()):
        raise AppError(
            ErrorCode.RATE_LIMITED,
            "Too many questions in a short time. Please wait a moment and try again.",
            status_code=429,
            diagnostic=f"analyst rate limit exceeded for {key}",
        )


@router.patch("/memories", response_model=MemoryResponse)
def update_memory(
    body: MemoryUpdateRequest,
    ctx: TenantContextDep,
    svc: AnalystServiceDep,
    role: WriteRoleDep,
) -> MemoryResponse:
    """§11.7's editable workspace memory (owner/member; audited)."""
    require_write_role(role)
    snapshot = svc.set_memory(ctx, key=body.key, content=body.content)
    return MemoryResponse(
        key=snapshot.key,
        content=snapshot.content,
        provenance=snapshot.provenance,
        updated_at=snapshot.updated_at,
    )


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(
    conversation_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: AnalystServiceDep,
    role: WriteRoleDep,
) -> None:
    """v9.2: remove one chat and its thread (owner/admin; audited)."""
    require_write_role(role)
    svc.delete_conversation(ctx, conversation_id)


@router.delete("/memories/{key}", response_model=dict[str, str])
def delete_memory(
    key: str, ctx: TenantContextDep, svc: AnalystServiceDep, role: WriteRoleDep
) -> dict[str, str]:
    """§11.7's forget/remove behavior (owner/member; audited)."""
    require_write_role(role)
    svc.forget_memory(ctx, key=key)
    return {"status": "deleted", "key": key}


# --- the wire mappers ---------------------------------------------------------------


def _conversation(row: ConversationSnapshot) -> ConversationResponse:
    return ConversationResponse(
        id=row.id,
        title=row.title,
        user_id=row.user_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _message(row: MessageSnapshot) -> MessageResponse:
    return MessageResponse(
        id=row.id,
        conversation_id=row.conversation_id,
        role=row.role,
        content=row.content,
        run_id=row.run_id,
        citations=[
            CitationResponse(
                entity_type=item["entity_type"],
                entity_id=item["entity_id"],
                label=item.get("label") or "",
                url=item.get("url"),
                observed_at=item.get("observed_at"),
            )
            for item in row.citations
        ],
        abstention=row.abstention,
        created_at=row.created_at,
    )


def _run(row: AgentRunSnapshot) -> RunResponse:
    return RunResponse(
        id=row.id,
        conversation_id=row.conversation_id,
        provider=row.provider,
        model=row.model,
        prompt_version=row.prompt_version,
        status=row.status,
        question=row.question,
        answer_text=row.answer_text,
        abstention=row.abstention,
        citations=[
            CitationResponse(
                entity_type=item["entity_type"],
                entity_id=item["entity_id"],
                label=item.get("label") or "",
                url=item.get("url"),
                observed_at=item.get("observed_at"),
            )
            for item in row.citations
        ],
        tool_calls=[
            ToolCallResponse(
                name=item["name"],
                latency_ms=item["latency_ms"],
                ok=item["ok"],
                rows=item.get("rows"),
                error=item.get("error"),
            )
            for item in row.tool_calls
        ],
        token_usage=row.token_usage,
        latency_ms=row.latency_ms,
        error_code=row.error_code,
        created_at=row.created_at,
    )


_ = (UNAVAILABLE_TEXT,)  # re-exported for tests

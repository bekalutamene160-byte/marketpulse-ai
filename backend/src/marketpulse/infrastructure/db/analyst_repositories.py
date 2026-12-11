"""SQL repositories for the AI Analyst (Phase 12, blueprint §11).

Same discipline as every repository here: the tenant id is on every query AND
the tenant GUC filters again underneath, writes flush so read-your-own-writes
holds, and rows map to the domain read shapes — the application layer never
sees an ORM. Conversation listing is user-visible org-wide (§11.7 scopes to
the thread/workspace); messages order oldest-first inside a conversation.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from marketpulse.application.ports.analyst import ConversationCreate
from marketpulse.domain.analyst import (
    AgentRunSnapshot,
    ConversationSnapshot,
    MessageSnapshot,
    WorkspaceMemorySnapshot,
)
from marketpulse.infrastructure.db.models.analyst import (
    AgentRunORM,
    ConversationMessageORM,
    ConversationORM,
    WorkspaceMemoryORM,
)


def _to_conversation(row: ConversationORM) -> ConversationSnapshot:
    return ConversationSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        user_id=row.user_id,
        title=row.title,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_message(row: ConversationMessageORM) -> MessageSnapshot:
    return MessageSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        conversation_id=row.conversation_id,
        role=row.role,
        content=row.content,
        run_id=row.run_id,
        citations=[dict(item) for item in (row.citations or [])],
        abstention=row.abstention,
        created_at=row.created_at,
    )


def _to_run(row: AgentRunORM) -> AgentRunSnapshot:
    return AgentRunSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        conversation_id=row.conversation_id,
        provider=row.provider,
        model=row.model,
        prompt_version=row.prompt_version,
        status=row.status,
        question=row.question,
        answer_text=row.answer_text,
        abstention=row.abstention,
        citations=[dict(item) for item in (row.citations or [])],
        tool_calls=[dict(item) for item in (row.tool_calls or [])],
        token_usage=dict(row.token_usage) if row.token_usage else None,
        latency_ms=row.latency_ms,
        error_code=row.error_code,
        created_at=row.created_at,
    )


def _to_memory(row: WorkspaceMemoryORM) -> WorkspaceMemorySnapshot:
    return WorkspaceMemorySnapshot(
        id=row.id,
        organization_id=row.organization_id,
        author_user_id=row.author_user_id,
        key=row.key,
        content=row.content,
        provenance=row.provenance,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SqlAlchemyConversationRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def create(
        self, org_id: uuid.UUID, spec: ConversationCreate, *, at: datetime
    ) -> ConversationSnapshot:
        row = ConversationORM(
            id=uuid.uuid4(),
            organization_id=org_id,
            user_id=spec.user_id,
            title=spec.title,
            created_at=at,
            updated_at=at,
        )
        self._session.add(row)
        self._session.flush()
        return _to_conversation(row)

    def get(self, conversation_id: uuid.UUID, org_id: uuid.UUID) -> ConversationSnapshot | None:
        row = self._session.execute(
            select(ConversationORM).where(
                ConversationORM.id == conversation_id,
                ConversationORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_conversation(row) if row is not None else None

    def list(
        self,
        org_id: uuid.UUID,
        *,
        user_id: uuid.UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[ConversationSnapshot]:
        stmt = select(ConversationORM).where(ConversationORM.organization_id == org_id)
        if user_id is not None:
            stmt = stmt.where(ConversationORM.user_id == user_id)
        stmt = stmt.order_by(ConversationORM.created_at.desc()).limit(limit).offset(offset)
        rows = self._session.execute(stmt).scalars().all()
        return [_to_conversation(r) for r in rows]

    def touch(self, conversation_id: uuid.UUID, org_id: uuid.UUID, *, at: datetime) -> bool:
        result = self._session.execute(
            update(ConversationORM)
            .where(
                ConversationORM.id == conversation_id,
                ConversationORM.organization_id == org_id,
            )
            .values(updated_at=at)
        )
        self._session.flush()
        rowcount: int = result.rowcount or 0  # type: ignore[attr-defined]
        return rowcount > 0

    def add_message(
        self,
        org_id: uuid.UUID,
        conversation_id: uuid.UUID,
        *,
        role: str,
        content: str,
        run_id: uuid.UUID | None,
        citations: Sequence[dict[str, object]],
        abstention: str | None,
        at: datetime,
    ) -> MessageSnapshot:
        row = ConversationMessageORM(
            id=uuid.uuid4(),
            organization_id=org_id,
            conversation_id=conversation_id,
            run_id=run_id,
            role=role,
            content=content,
            citations=list(citations),
            abstention=abstention,
            created_at=at,
        )
        self._session.add(row)
        self._session.flush()
        return _to_message(row)

    def messages(
        self, org_id: uuid.UUID, conversation_id: uuid.UUID, *, limit: int = 200
    ) -> Sequence[MessageSnapshot]:
        rows = (
            self._session.execute(
                select(ConversationMessageORM)
                .where(
                    ConversationMessageORM.organization_id == org_id,
                    ConversationMessageORM.conversation_id == conversation_id,
                )
                .order_by(ConversationMessageORM.created_at.asc(), ConversationMessageORM.id.asc())
                .limit(limit)
            )
            .scalars()
            .all()
        )
        return [_to_message(r) for r in rows]

    def delete(self, conversation_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        row = self._session.execute(
            select(ConversationORM).where(
                ConversationORM.id == conversation_id,
                ConversationORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if row is None:
            return False
        # Messages/agent_runs reference conversations with ondelete=CASCADE, so
        # the DB removes the thread's history with the conversation itself.
        self._session.delete(row)
        self._session.flush()
        return True


class SqlAlchemyAgentRunRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def create(self, snapshot: AgentRunSnapshot) -> AgentRunSnapshot:
        row = AgentRunORM(
            id=snapshot.id,
            organization_id=snapshot.organization_id,
            conversation_id=snapshot.conversation_id,
            provider=snapshot.provider,
            model=snapshot.model,
            prompt_version=snapshot.prompt_version,
            status=snapshot.status,
            question=snapshot.question,
            answer_text=snapshot.answer_text,
            abstention=snapshot.abstention,
            citations=snapshot.citations,
            tool_calls=snapshot.tool_calls,
            token_usage=snapshot.token_usage,
            latency_ms=snapshot.latency_ms,
            error_code=snapshot.error_code,
            created_at=snapshot.created_at,
        )
        self._session.add(row)
        self._session.flush()
        return _to_run(row)

    def get(self, run_id: uuid.UUID, org_id: uuid.UUID) -> AgentRunSnapshot | None:
        row = self._session.execute(
            select(AgentRunORM).where(
                AgentRunORM.id == run_id,
                AgentRunORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_run(row) if row is not None else None

    def list(
        self, org_id: uuid.UUID, *, limit: int = 100, offset: int = 0
    ) -> Sequence[AgentRunSnapshot]:
        rows = (
            self._session.execute(
                select(AgentRunORM)
                .where(AgentRunORM.organization_id == org_id)
                .order_by(AgentRunORM.created_at.desc(), AgentRunORM.id.desc())
                .limit(limit)
                .offset(offset)
            )
            .scalars()
            .all()
        )
        return [_to_run(row) for row in rows]

    def count_since(self, org_id: uuid.UUID, since: datetime) -> int:
        return int(
            self._session.execute(
                select(func.count())
                .select_from(AgentRunORM)
                .where(AgentRunORM.organization_id == org_id, AgentRunORM.created_at >= since)
            ).scalar_one()
        )


class SqlAlchemyWorkspaceMemoryRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def list(self, org_id: uuid.UUID) -> list[WorkspaceMemorySnapshot]:
        rows = (
            self._session.execute(
                select(WorkspaceMemoryORM)
                .where(WorkspaceMemoryORM.organization_id == org_id)
                .order_by(WorkspaceMemoryORM.key.asc())
            )
            .scalars()
            .all()
        )
        return [_to_memory(r) for r in rows]

    def upsert(
        self,
        org_id: uuid.UUID,
        *,
        author_user_id: uuid.UUID,
        key: str,
        content: str,
        provenance: str,
        at: datetime,
    ) -> WorkspaceMemorySnapshot:
        row = self._session.execute(
            select(WorkspaceMemoryORM).where(
                WorkspaceMemoryORM.organization_id == org_id,
                WorkspaceMemoryORM.key == key,
            )
        ).scalar_one_or_none()
        if row is None:
            row = WorkspaceMemoryORM(
                id=uuid.uuid4(),
                organization_id=org_id,
                author_user_id=author_user_id,
                key=key,
                created_at=at,
            )
            self._session.add(row)
        row.content = content
        row.provenance = provenance
        row.updated_at = at
        self._session.flush()
        return _to_memory(row)

    def delete(self, org_id: uuid.UUID, key: str) -> bool:
        row = self._session.execute(
            select(WorkspaceMemoryORM).where(
                WorkspaceMemoryORM.organization_id == org_id,
                WorkspaceMemoryORM.key == key,
            )
        ).scalar_one_or_none()
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        return True

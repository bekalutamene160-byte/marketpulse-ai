"""AI Analyst tables (Phase 12, blueprint §11 + FR-070..076 + §7.4).

Four additive tables (no existing table changes):

- ``conversations`` — one chat thread per (org, user), workspace-scoped (§11.7).
- ``conversation_messages`` — role user|analyst; the analyst message carries its
  citations (evidence ids + urls + observation timestamps, FR-073), its run id,
  and the abstention reason when it declined (FR-074).
- ``agent_runs`` — the FR-075 record: provider, model, prompt_version, the tool
  calls with latencies, token usage when the provider reports it, latency_ms,
  status (succeeded|abstained|unavailable|failed), error_code
  (LLM_PROVIDER_UNAVAILABLE per §18.3), the question and the final text.
- ``workspace_memories`` — explicit, structured, provenance-carrying rows
  (§11.7: visible/editable/deletable, author + time).

RLS on every table (ADR-0022), least-privilege grants (ADR-0023). Audit actions
analyst.question_asked / analyst.memory_changed record usage.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def _app_role() -> str:
    role = os.environ.get("MP_DB_APP_ROLE", "marketpulse_app")
    if not _ROLE_NAME.match(role):
        raise RuntimeError(
            f"MP_DB_APP_ROLE {role!r} is not a safe role name "
            "(must start with a lowercase letter and contain only a-z0-9_)."
        )
    return role


def _tenant_predicate(column: str) -> str:
    return f"{column}::text = current_setting('app.tenant_id', true)"


def upgrade() -> None:
    # --- conversations (workspace-scoped threads) ------------------------------
    op.create_table(
        "conversations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_conversations_org_created_at",
        "conversations",
        ["organization_id", sa.text("created_at DESC")],
    )

    # --- agent runs (the FR-075 record) -----------------------------------------
    op.create_table(
        "agent_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("prompt_version", sa.String(40), nullable=False),
        # status: succeeded|abstained|unavailable|failed (closed set in the service)
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer_text", sa.Text(), nullable=True),
        sa.Column("abstention", sa.String(40), nullable=True),
        sa.Column("citations", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("tool_calls", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("token_usage", postgresql.JSONB(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(60), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_agent_runs_org_created_at",
        "agent_runs",
        ["organization_id", sa.text("created_at DESC")],
    )

    # --- messages (role + citations + run ref + abstention) ---------------------
    op.create_table(
        "conversation_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agent_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("citations", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("abstention", sa.String(40), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_messages_org_conversation",
        "conversation_messages",
        ["organization_id", "conversation_id", "created_at"],
    )

    # --- explicit workspace memory (§11.7's fifth layer) ------------------------
    op.create_table(
        "workspace_memories",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "author_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("provenance", sa.String(200), nullable=False, server_default="owner entry"),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("organization_id", "key", name="uq_memory_org_key"),
    )

    # --- row-level security (ADR-0022) on all four tables ----------------------
    for table in ("conversations", "conversation_messages", "agent_runs", "workspace_memories"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            f"FOR ALL USING ({_tenant_predicate('organization_id')}) "
            f"WITH CHECK ({_tenant_predicate('organization_id')})"
        )

    # --- least-privilege grants (ADR-0023) --------------------------------
    app_role = _app_role()
    for table in ("conversations", "conversation_messages", "agent_runs", "workspace_memories"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {app_role}")


def downgrade() -> None:
    op.drop_index("ix_messages_org_conversation", table_name="conversation_messages")
    op.drop_table("conversation_messages")
    op.drop_index("ix_agent_runs_org_created_at", table_name="agent_runs")
    op.drop_table("agent_runs")
    op.drop_index("ix_conversations_org_created_at", table_name="conversations")
    op.drop_table("conversations")
    op.drop_table("workspace_memories")

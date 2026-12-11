"""Widen agent_runs.provider to 100 characters.

Revision ID: 0016
Revises: 0015

v9.7 (found live on the E2E pass): the honest deterministic-fallback provider
labels are longer than the original 40-character column - e.g.
"auto (no API key set - deterministic fallback)" is 47 - so EVERY analyst ask
without an LLM key failed the INSERT with StringDataRightTruncation and the
route answered a raw 500 (the owner's "the AI analyst just causes the API
error"). A named provider without a key reaches 64, and the PydanticAI-missing
label 68; 100 covers every honest label with room to spare.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "agent_runs",
        "provider",
        existing_type=sa.String(length=40),
        type_=sa.String(length=100),
        existing_nullable=False,
    )


def downgrade() -> None:
    # Narrowing back can fail when rows carry a long fallback label; that is
    # expected (widening migrations are the safe direction).
    op.alter_column(
        "agent_runs",
        "provider",
        existing_type=sa.String(length=100),
        type_=sa.String(length=40),
        existing_nullable=False,
    )

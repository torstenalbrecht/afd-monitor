"""add monitored_channels table

Revision ID: 0002_monitored_channels
Revises: 0001_initial
Create Date: 2026-09-06
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_monitored_channels"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "monitored_channels",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),        # "telegram" | "rss" | "tiktok"
        sa.Column("handle", sa.String(512), nullable=False),     # Kanal-Username / Feed-URL
        sa.Column("bundesland", sa.String(32), nullable=True),   # None = Bund
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("added_from_candidate_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("candidate_sources.id"), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.UniqueConstraint("kind", "handle", name="uq_monitored_channel"),
    )


def downgrade() -> None:
    op.drop_table("monitored_channels")

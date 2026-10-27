"""add channel_stats table

Revision ID: 0003_channel_stats
Revises: 0002_monitored_channels
Create Date: 2026-09-06
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_channel_stats"
down_revision: Union[str, None] = "0002_monitored_channels"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "channel_stats",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "channel_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("monitored_channels.id"),
            nullable=False,
        ),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("subscriber_count", sa.Integer(), nullable=True),
    )
    op.create_index("ix_channel_stats_channel_recorded",
                    "channel_stats", ["channel_id", "recorded_at"])


def downgrade() -> None:
    op.drop_index("ix_channel_stats_channel_recorded", table_name="channel_stats")
    op.drop_table("channel_stats")

"""add post_reactions table

Revision ID: 0004_post_reactions
Revises: 0003_channel_stats
Create Date: 2026-09-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_post_reactions"
down_revision: Union[str, None] = "0003_channel_stats"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "post_reactions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "post_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("posts.id"),
            nullable=False,
        ),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        # Kennzahlen
        sa.Column("retweet_count", sa.Integer(), nullable=True),
        sa.Column("like_count", sa.Integer(), nullable=True),
        sa.Column("reply_count", sa.Integer(), nullable=True),
        sa.Column("quote_count", sa.Integer(), nullable=True),
        # Stimmungsmessung (LLM)
        sa.Column("sentiment", sa.String(16), nullable=True),   # "positiv"|"negativ"|"neutral"|"gemischt"
        sa.Column("sentiment_note", sa.Text(), nullable=True),  # 1-2 Saetze Begruendung
        sa.UniqueConstraint("post_id", name="uq_post_reactions_post_id"),
    )
    op.create_index("ix_post_reactions_fetched", "post_reactions", ["fetched_at"])


def downgrade() -> None:
    op.drop_index("ix_post_reactions_fetched", table_name="post_reactions")
    op.drop_table("post_reactions")

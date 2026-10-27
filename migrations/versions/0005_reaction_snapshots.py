"""add post_reaction_snapshots and viral alerts

Revision ID: 0005_reaction_snapshots
Revises: 0004_post_reactions
Create Date: 2026-09-10
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_reaction_snapshots"
down_revision: Union[str, None] = "0004_post_reactions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Zeitreihe der Engagement-Zahlen pro Post
    op.create_table(
        "post_reaction_snapshots",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("post_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("posts.id"), nullable=False),
        sa.Column("snapshot_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("hours_after_publish", sa.Integer(), nullable=True),
        sa.Column("retweet_count", sa.Integer(), nullable=True),
        sa.Column("like_count", sa.Integer(), nullable=True),
        sa.Column("reply_count", sa.Integer(), nullable=True),
        sa.Column("quote_count", sa.Integer(), nullable=True),
    )
    op.create_index("ix_reaction_snapshots_post",
                    "post_reaction_snapshots", ["post_id", "snapshot_at"])

    # Alert-Spalten in post_reactions
    op.add_column("post_reactions",
        sa.Column("is_viral_alert", sa.Boolean(), nullable=False,
                  server_default=sa.false()))
    op.add_column("post_reactions",
        sa.Column("alert_reason", sa.Text(), nullable=True))
    op.add_column("post_reactions",
        sa.Column("alert_notified_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("post_reactions", "alert_notified_at")
    op.drop_column("post_reactions", "alert_reason")
    op.drop_column("post_reactions", "is_viral_alert")
    op.drop_index("ix_reaction_snapshots_post",
                  table_name="post_reaction_snapshots")
    op.drop_table("post_reaction_snapshots")

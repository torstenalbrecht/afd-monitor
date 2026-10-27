"""initial schema — alle Tabellen in einer Migration

Revision ID: 0001_initial
Revises:
Create Date: 2026-08-12
"""
from typing import Sequence, Union
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table("posts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("source_id", sa.String(256), nullable=False),
        sa.Column("channel_or_account", sa.String(256), nullable=False),
        sa.Column("bundesland", sa.String(32), nullable=True),
        sa.Column("author_display_name", sa.String(256), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("url", sa.String(1024), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("matched_keywords", sa.String(512), nullable=True),
        sa.Column("is_filtered_out", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("agent_reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("agent_relevant", sa.Boolean(), nullable=True),
        sa.Column("agent_note", sa.Text(), nullable=True),
        sa.Column("agent_steps_taken", sa.Integer(), nullable=True),
        sa.UniqueConstraint("content_hash", name="uq_posts_content_hash"),
    )
    op.create_index("ix_posts_source_published", "posts", ["source", "published_at"])
    op.create_index("ix_posts_bundesland", "posts", ["bundesland"])

    op.create_table("daily_summaries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("summary_date", sa.Date(), nullable=False),
        sa.Column("bundesland", sa.String(32), nullable=True),
        sa.Column("post_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("summary_text", sa.Text(), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("summary_date", "bundesland", name="uq_summary_date_bundesland"),
    )

    op.create_table("summary_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("summary_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("daily_summaries.id"), nullable=False),
        sa.Column("post_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("posts.id"), nullable=False),
    )

    op.create_table("linked_resources",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("post_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("posts.id"), nullable=False),
        sa.Column("url", sa.String(2048), nullable=False),
        sa.Column("domain", sa.String(256), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error_message", sa.String(512), nullable=True),
        sa.Column("title", sa.String(512), nullable=True),
        sa.Column("extracted_text", sa.Text(), nullable=True),
        sa.Column("llm_note", sa.Text(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("post_id", "url", name="uq_linked_resource"),
    )

    op.create_table("program_documents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("level", sa.String(32), nullable=False),
        sa.Column("title", sa.String(512), nullable=False),
        sa.Column("url", sa.String(2048), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("url", name="uq_program_document_url"),
    )

    op.create_table("program_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("program_documents.id"), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("full_text", sa.Text(), nullable=False),
        sa.Column("diff_from_previous", sa.Text(), nullable=True),
        sa.Column("change_summary", sa.Text(), nullable=True),
    )

    op.create_table("candidate_sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("url", sa.String(2048), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("discovered_from_post_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("posts.id"), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("candidate_sources")
    op.drop_table("program_versions")
    op.drop_table("program_documents")
    op.drop_table("linked_resources")
    op.drop_table("summary_items")
    op.drop_table("daily_summaries")
    op.drop_index("ix_posts_bundesland", "posts")
    op.drop_index("ix_posts_source_published", "posts")
    op.drop_table("posts")

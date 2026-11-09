"""Presseschau-Video: Entwuerfe mit Freigabe (/admin/video)

Revision ID: 0020_video_drafts
Revises: 0019_summary_total
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0020_video_drafts"
down_revision = "0019_summary_total"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "video_drafts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("summary_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("daily_summaries.id"), nullable=True),
        sa.Column("title", sa.String(120), nullable=False, server_default=""),
        sa.Column("script_text", sa.Text, nullable=False),
        sa.Column("caption", sa.Text, nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("problems", sa.Text, nullable=True),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("video_file", sa.String(256), nullable=True),
        sa.Column("duration_seconds", sa.Integer, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rendered_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_video_drafts_day", "video_drafts", ["day"], unique=True)
    op.create_index("ix_video_drafts_status", "video_drafts", ["status"])


def downgrade():
    op.drop_index("ix_video_drafts_status", table_name="video_drafts")
    op.drop_index("ix_video_drafts_day", table_name="video_drafts")
    op.drop_table("video_drafts")

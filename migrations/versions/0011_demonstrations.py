"""add demonstrations table

Revision ID: 0011_demonstrations
Revises: 0010_analyse_cache
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0011_demonstrations"
down_revision = "0010_analyse_cache"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "demonstrations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("city", sa.String(100), nullable=False),
        sa.Column("bundesland", sa.String(32)),
        sa.Column("lat", sa.Float()),
        sa.Column("lon", sa.Float()),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("meeting_point", sa.String(200)),
        sa.Column("organizer", sa.String(200)),
        sa.Column("url", sa.String(500)),
        sa.Column("description", sa.Text()),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("submitted_by_public", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_demos_status_starts", "demonstrations", ["status", "starts_at"])


def downgrade():
    op.drop_index("ix_demos_status_starts", table_name="demonstrations")
    op.drop_table("demonstrations")

"""Archiv-Funktion und Desinformations-Tracking

Revision ID: 0009_archiv_faktencheck
Revises: 0008_tiktok_handle
Create Date: 2026-09-25
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0009_archiv_faktencheck"
down_revision: Union[str, None] = "0008_tiktok_handle"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Archiv: Screenshots und gelöschte Posts
    op.create_table(
        "post_archives",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"),
                  primary_key=True),
        sa.Column("post_id", sa.UUID(),
                  sa.ForeignKey("posts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("screenshot_path", sa.String(512), nullable=True),
        sa.Column("screenshot_url", sa.String(512), nullable=True),
        sa.Column("original_url", sa.String(1024), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), default=False),
        sa.Column("deletion_detected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("page_html", sa.Text(), nullable=True),
        sa.Column("archive_org_url", sa.String(512), nullable=True),
    )
    op.create_index("ix_post_archives_post_id", "post_archives", ["post_id"])
    op.create_index("ix_post_archives_is_deleted", "post_archives", ["is_deleted"])

    # Faktenchecks
    op.create_table(
        "faktenchecks",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"),
                  primary_key=True),
        sa.Column("titel", sa.String(512), nullable=False),
        sa.Column("quelle", sa.String(128), nullable=False),
        sa.Column("url", sa.String(1024), nullable=False, unique=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("bewertung", sa.String(64), nullable=True),
        sa.Column("keywords", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()")),
    )
    op.create_index("ix_faktenchecks_quelle", "faktenchecks", ["quelle"])
    op.create_index("ix_faktenchecks_published_at", "faktenchecks", ["published_at"])

    # Verknüpfung Post ↔ Faktencheck (n:m)
    op.create_table(
        "post_faktenchecks",
        sa.Column("post_id", sa.UUID(),
                  sa.ForeignKey("posts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("faktencheck_id", sa.UUID(),
                  sa.ForeignKey("faktenchecks.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("relevanz_score", sa.Float(), nullable=True),
        sa.Column("matched_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("post_faktenchecks")
    op.drop_table("faktenchecks")
    op.drop_table("post_archives")

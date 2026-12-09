"""Archiv: Versuche zaehlen (archive.org erneut versuchen) und Loeschpruefung reihum

Revision ID: 0021_archiv_versuche
Revises: 0020_video_drafts
"""
import sqlalchemy as sa
from alembic import op

revision = "0021_archiv_versuche"
down_revision = "0020_video_drafts"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("post_archives", sa.Column("wayback_attempts", sa.Integer, nullable=False, server_default="1"))
    op.add_column("post_archives", sa.Column("wayback_tried_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("post_archives", sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True))
    # vorhandene Eintraege: einmal versucht, zum Zeitpunkt der Archivierung
    op.execute("UPDATE post_archives SET wayback_tried_at = archived_at")
    op.create_index("ix_post_archives_retry", "post_archives", ["wayback_tried_at"],
                    postgresql_where=sa.text("archive_org_url IS NULL"))
    op.create_index("ix_post_archives_checked", "post_archives", ["checked_at"],
                    postgresql_where=sa.text("is_deleted = false"))


def downgrade():
    op.drop_index("ix_post_archives_checked", table_name="post_archives")
    op.drop_index("ix_post_archives_retry", table_name="post_archives")
    op.drop_column("post_archives", "checked_at")
    op.drop_column("post_archives", "wayback_tried_at")
    op.drop_column("post_archives", "wayback_attempts")

"""Presseschau nur nach redaktioneller Freigabe: Entwurf-Status, Freigabezeit, KI-Hinweis fuer Altbestand

Revision ID: 0024_presseschau_freigabe
Revises: 0023_video_entfernen
"""
import sqlalchemy as sa
from alembic import op

revision = "0024_presseschau_freigabe"
down_revision = "0023_video_entfernen"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("daily_summaries", sa.Column("entwurf", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("daily_summaries", sa.Column("ki_hinweis", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("daily_summaries", sa.Column("veroeffentlicht_am", sa.DateTime(timezone=True), nullable=True))
    op.add_column("daily_summaries", sa.Column("bearbeitet_am", sa.DateTime(timezone=True), nullable=True))
    # Bisherige Presseschauen wurden ungeprueft automatisch veroeffentlicht: sie bleiben online und behalten den KI-Hinweis
    op.execute("UPDATE daily_summaries SET ki_hinweis = true, veroeffentlicht_am = generated_at")
    op.create_index("ix_daily_summaries_entwurf", "daily_summaries", ["entwurf"])


def downgrade():
    op.drop_index("ix_daily_summaries_entwurf", "daily_summaries")
    for c in ("bearbeitet_am", "veroeffentlicht_am", "ki_hinweis", "entwurf"):
        op.drop_column("daily_summaries", c)

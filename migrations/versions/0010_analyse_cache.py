"""Cache-Tabellen für Analyse-Ergebnisse

Revision ID: 0010_analyse_cache
Revises: 0009_archiv_faktencheck
Create Date: 2026-09-25
"""
from alembic import op
import sqlalchemy as sa

revision = "0010_analyse_cache"
down_revision = "0009_archiv_faktencheck"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "anfragen_analyse_cache",
        sa.Column("zeitraum_tage", sa.Integer(), primary_key=True),
        sa.Column("result_json",   sa.Text(), nullable=False),
        sa.Column("created_at",    sa.DateTime(timezone=True),
                  server_default=sa.text("now()")),
    )
    op.create_table(
        "cross_partei_cache",
        sa.Column("zeitraum_tage", sa.Integer(), primary_key=True),
        sa.Column("result_json",   sa.Text(), nullable=False),
        sa.Column("created_at",    sa.DateTime(timezone=True),
                  server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("cross_partei_cache")
    op.drop_table("anfragen_analyse_cache")

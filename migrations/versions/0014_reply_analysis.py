"""Antwort-Analyse: post_reply_analyses (nur aggregierte Zaehler, keine Texte, keine Konten)

Revision ID: 0014_reply_analysis
Revises: 0013_umfeld_category

VOR dem Neustart der App ausfuehren:
  docker compose run --rm app alembic upgrade head
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014_reply_analysis"
down_revision = "0013_umfeld_category"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "post_reply_analyses",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("post_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("posts.id"), nullable=False),
        sa.Column("analyzed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sample_size", sa.Integer, nullable=False),
        sa.Column("n_fremdenfeindlich", sa.Integer, nullable=False, server_default="0"),
        sa.Column("n_extrem", sa.Integer, nullable=False, server_default="0"),
        sa.Column("n_sonstige", sa.Integer, nullable=False, server_default="0"),
        sa.Column("n_unklar", sa.Integer, nullable=False, server_default="0"),
        sa.Column("reply_count_at_analysis", sa.Integer, nullable=True),
        sa.Column("method", sa.String(64), nullable=True),
        sa.UniqueConstraint("post_id", name="uq_post_reply_analyses_post_id"),
    )


def downgrade():
    op.drop_table("post_reply_analyses")

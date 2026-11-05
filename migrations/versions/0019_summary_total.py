"""Presseschau: Gesamtzahl der Beitraege des Zeitraums (post_count = davon im Wortlaut ausgewertet)

Revision ID: 0019_summary_total
Revises: 0018_newsletter_daily
"""
import sqlalchemy as sa
from alembic import op

revision = "0019_summary_total"
down_revision = "0018_newsletter_daily"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("daily_summaries", sa.Column("total_count", sa.Integer, nullable=True))


def downgrade():
    op.drop_column("daily_summaries", "total_count")

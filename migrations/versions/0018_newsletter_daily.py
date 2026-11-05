"""Newsletter: Auswahl Tagesbericht (taeglich) und/oder Wochenbericht

Revision ID: 0018_newsletter_daily
Revises: 0017_newsletter
"""
import sqlalchemy as sa
from alembic import op

revision = "0018_newsletter_daily"
down_revision = "0017_newsletter"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("newsletter_subscribers", sa.Column("daily", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("newsletter_subscribers", sa.Column("weekly", sa.Boolean, nullable=False, server_default=sa.true()))


def downgrade():
    op.drop_column("newsletter_subscribers", "weekly")
    op.drop_column("newsletter_subscribers", "daily")

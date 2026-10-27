"""app_state, pageview_daily, referrer_daily (Quellen-Gesundheit, Eigenstatistik)

Revision ID: 0012_health_stats
Revises: 0011_demonstrations
"""
import sqlalchemy as sa
from alembic import op

revision = "0012_health_stats"
down_revision = "0011_demonstrations"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "app_state",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "pageview_daily",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("path", sa.String(160), nullable=False),
        sa.Column("channel", sa.String(8), nullable=False),
        sa.Column("views", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("visitors", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("day", "path", "channel", name="uq_pageview_daily"),
    )
    op.create_index("ix_pageview_daily_day", "pageview_daily", ["day"])
    op.create_table(
        "referrer_daily",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("domain", sa.String(100), nullable=False),
        sa.Column("views", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("day", "domain", name="uq_referrer_daily"),
    )
    op.create_index("ix_referrer_daily_day", "referrer_daily", ["day"])


def downgrade():
    op.drop_table("referrer_daily")
    op.drop_table("pageview_daily")
    op.drop_table("app_state")

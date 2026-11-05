"""Newsletter: Abonnent:innen (Double-Opt-in) und verschickte Ausgaben

Revision ID: 0017_newsletter
Revises: 0016_blog_posts

VOR dem Neustart der App ausfuehren:
  docker compose run --rm app alembic upgrade head
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0017_newsletter"
down_revision = "0016_blog_posts"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade():
    op.create_table(
        "newsletter_subscribers",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("token", sa.String(64), nullable=False),
        sa.Column("created_at", TS, server_default=sa.func.now()),
        sa.Column("confirm_sent_at", TS),
        sa.Column("confirmed_at", TS),
        sa.Column("unsubscribed_at", TS),
    )
    op.create_index("ix_newsletter_subscribers_email", "newsletter_subscribers", ["email"], unique=True)
    op.create_index("ix_newsletter_subscribers_token", "newsletter_subscribers", ["token"], unique=True)
    op.create_table(
        "newsletter_issues",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("slug", sa.String(160), nullable=False, unique=True),
        sa.Column("subject", sa.String(300), nullable=False),
        sa.Column("sent_at", TS, server_default=sa.func.now()),
        sa.Column("recipients", sa.Integer, nullable=False, server_default="0"),
        sa.Column("failed", sa.Integer, nullable=False, server_default="0"),
    )


def downgrade():
    op.drop_table("newsletter_issues")
    op.drop_table("newsletter_subscribers")

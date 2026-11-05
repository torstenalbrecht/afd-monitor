"""Eigener Blog unter afd-monitor.de/blog

Revision ID: 0016_blog_posts
Revises: 0015_aw_meta_oparl

VOR dem Neustart der App ausfuehren:
  docker compose run --rm app alembic upgrade head
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0016_blog_posts"
down_revision = "0015_aw_meta_oparl"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade():
    op.create_table(
        "blog_posts",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("slug", sa.String(160), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False, server_default="tagesbericht"),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("excerpt", sa.Text),
        sa.Column("body_md", sa.Text, nullable=False),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("tags", sa.String(300), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("created_at", TS, server_default=sa.func.now()),
        sa.Column("updated_at", TS),
        sa.Column("published_at", TS),
    )
    op.create_index("ix_blog_posts_slug", "blog_posts", ["slug"], unique=True)
    op.create_index("ix_blog_posts_day", "blog_posts", ["day"])
    op.create_index("ix_blog_posts_status", "blog_posts", ["status"])


def downgrade():
    op.drop_table("blog_posts")

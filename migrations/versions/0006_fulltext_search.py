"""add fulltext search index on posts

Revision ID: 0006_fulltext_search
Revises: 0005_reaction_snapshots
Create Date: 2026-09-14
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0006_fulltext_search"
down_revision: Union[str, None] = "0005_reaction_snapshots"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # GIN-Index fuer Volltextsuche auf text + channel_or_account
    op.execute("""
        CREATE INDEX ix_posts_fulltext
        ON posts
        USING GIN (
            to_tsvector(
                'german',
                coalesce(text, '') || ' ' || coalesce(channel_or_account, '')
            )
        )
        WHERE is_filtered_out = false
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_posts_fulltext")

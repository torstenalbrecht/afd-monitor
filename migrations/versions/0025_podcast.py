"""Podcast zum Wochenbericht: Folgen (selbst eingesprochen), Audio im Dateisystem

Revision ID: 0025_podcast
Revises: 0024_presseschau_freigabe

VOR dem Neustart der App ausfuehren:
  docker compose run --rm app alembic upgrade head
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0025_podcast"
down_revision = "0024_presseschau_freigabe"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade():
    op.create_table(
        "podcast_episodes",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("week", sa.Date, nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("script", sa.Text, nullable=False, server_default=""),
        sa.Column("audio_file", sa.String(200)),
        sa.Column("audio_type", sa.String(40)),
        sa.Column("audio_bytes", sa.Integer),
        sa.Column("duration_s", sa.Integer),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("created_at", TS, server_default=sa.func.now()),
        sa.Column("updated_at", TS),
        sa.Column("published_at", TS),
    )
    op.create_index("ix_podcast_episodes_slug", "podcast_episodes", ["slug"], unique=True)
    op.create_index("ix_podcast_episodes_week", "podcast_episodes", ["week"], unique=True)
    op.create_index("ix_podcast_episodes_status", "podcast_episodes", ["status"])


def downgrade():
    op.drop_table("podcast_episodes")

"""YouTube, Koordinationserkennung, Personen-Tracker, Changelog

Revision ID: 0007_youtube_coordination_persons
Revises: 0006_fulltext_search
Create Date: 2026-09-14
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0007_yt_coord_persons"
down_revision: Union[str, None] = "0006_fulltext_search"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # WICHTIG: persons zuerst anlegen -- andere Tabellen haben FK auf persons

    # Personen-Profile
    op.create_table(
        "persons",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("slug", sa.String(128), unique=True, nullable=False),
        sa.Column("role", sa.String(256), nullable=True),
        sa.Column("bundesland", sa.String(32), nullable=True),
        sa.Column("party_level", sa.String(64), nullable=True),
        sa.Column("telegram_handle", sa.String(128), nullable=True),
        sa.Column("twitter_handle", sa.String(128), nullable=True),
        sa.Column("youtube_channel_id", sa.String(64), nullable=True),
        sa.Column("wikipedia_url", sa.String(512), nullable=True),
        sa.Column("bundestag_id", sa.String(64), nullable=True),
        sa.Column("bio_summary", sa.Text, nullable=True),
        sa.Column("active", sa.Boolean, default=True),
        sa.Column("added_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_persons_slug", "persons", ["slug"])
    op.create_index("ix_persons_bundesland", "persons", ["bundesland"])

    # YouTube-Kanaele (FK auf persons)
    op.create_table(
        "youtube_channels",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("channel_id", sa.String(64), unique=True, nullable=False),
        sa.Column("channel_name", sa.String(256), nullable=False),
        sa.Column("person_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("persons.id"), nullable=True),
        sa.Column("bundesland", sa.String(32), nullable=True),
        sa.Column("active", sa.Boolean, default=True),
        sa.Column("added_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("note", sa.Text, nullable=True),
    )

    # YouTube-Videos (FK auf persons)
    op.create_table(
        "youtube_videos",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("video_id", sa.String(32), unique=True, nullable=False),
        sa.Column("channel_id", sa.String(64), nullable=False),
        sa.Column("channel_name", sa.String(256), nullable=True),
        sa.Column("person_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("persons.id"), nullable=True),
        sa.Column("title", sa.String(512), nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("view_count", sa.Integer, nullable=True),
        sa.Column("like_count", sa.Integer, nullable=True),
        sa.Column("comment_count", sa.Integer, nullable=True),
        sa.Column("duration_seconds", sa.Integer, nullable=True),
        sa.Column("thumbnail_url", sa.String(512), nullable=True),
        sa.Column("llm_summary", sa.Text, nullable=True),
        sa.Column("collected_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now()),
    )
    op.create_index("ix_youtube_videos_channel", "youtube_videos", ["channel_id"])
    op.create_index("ix_youtube_videos_published", "youtube_videos", ["published_at"])

    # Koordinierte Posts
    op.create_table(
        "coordination_clusters",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("post_count", sa.Integer, default=1),
        sa.Column("source_count", sa.Integer, default=1),
        sa.Column("sample_text", sa.Text, nullable=True),
        sa.Column("is_alert", sa.Boolean, default=False),
        sa.Column("alert_reason", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_coordination_hash", "coordination_clusters", ["content_hash"])
    op.create_index("ix_coordination_alert", "coordination_clusters", ["is_alert"])

    # Changelog
    op.create_table(
        "changelog_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("release_date", sa.Date, nullable=False),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_changelog_date", "changelog_entries", ["release_date"])


def downgrade() -> None:
    op.drop_table("changelog_entries")
    op.drop_table("coordination_clusters")
    op.drop_index("ix_youtube_videos_published")
    op.drop_index("ix_youtube_videos_channel")
    op.drop_table("youtube_videos")
    op.drop_table("youtube_channels")
    op.drop_index("ix_persons_bundesland")
    op.drop_index("ix_persons_slug")
    op.drop_table("persons")
    op.drop_index("ix_coordination_alert")
    op.drop_index("ix_coordination_hash")

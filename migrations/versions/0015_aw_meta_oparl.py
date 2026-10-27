"""abgeordnetenwatch (Mandate, Abstimmungen, Nebeneinkuenfte), Meta-Werbebibliothek, OParl-Kommunalvorlagen

Revision ID: 0015_aw_meta_oparl
Revises: 0014_reply_analysis

VOR dem Neustart der App ausfuehren:
  docker compose run --rm app alembic upgrade head
"""
import sqlalchemy as sa
from alembic import op

revision = "0015_aw_meta_oparl"
down_revision = "0014_reply_analysis"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade():
    op.create_table(
        "aw_mandates",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("politician_id", sa.Integer, nullable=False, index=True),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("parliament", sa.String(128), nullable=False),
        sa.Column("period_id", sa.Integer, nullable=False, index=True),
        sa.Column("period_label", sa.String(256), nullable=False),
        sa.Column("fraction_id", sa.Integer),
        sa.Column("fraction_label", sa.String(256)),
        sa.Column("aw_url", sa.String(512)),
        sa.Column("updated_at", TS),
    )
    op.create_table(
        "aw_polls",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("period_id", sa.Integer, nullable=False, index=True),
        sa.Column("parliament", sa.String(128), nullable=False),
        sa.Column("title", sa.String(1024), nullable=False),
        sa.Column("poll_date", sa.Date, index=True),
        sa.Column("accepted", sa.Boolean),
        sa.Column("intro", sa.Text),
        sa.Column("aw_url", sa.String(512)),
        sa.Column("collected_at", TS),
    )
    op.create_table(
        "aw_votes",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("poll_id", sa.Integer, sa.ForeignKey("aw_polls.id"), nullable=False, index=True),
        sa.Column("mandate_id", sa.Integer, nullable=False, index=True),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("vote", sa.String(16), nullable=False),
    )
    op.create_table(
        "aw_sidejobs",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("mandate_id", sa.Integer, nullable=False, index=True),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("label", sa.String(1024), nullable=False),
        sa.Column("organization", sa.String(512)),
        sa.Column("category", sa.String(16)),
        sa.Column("income_level", sa.Integer),
        sa.Column("interval", sa.String(8)),
        sa.Column("data_change_date", sa.Date),
        sa.Column("updated_at", TS),
    )
    op.create_table(
        "meta_ads",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("page_id", sa.String(32), nullable=False, index=True),
        sa.Column("page_name", sa.String(256), nullable=False),
        sa.Column("bylines", sa.String(512)),
        sa.Column("body", sa.Text),
        sa.Column("link_title", sa.String(512)),
        sa.Column("start_at", TS, index=True),
        sa.Column("stop_at", TS),
        sa.Column("currency", sa.String(8)),
        sa.Column("spend_min", sa.Integer),
        sa.Column("spend_max", sa.Integer),
        sa.Column("impressions_min", sa.Integer),
        sa.Column("impressions_max", sa.Integer),
        sa.Column("platforms", sa.String(128)),
        sa.Column("regions", sa.Text),
        sa.Column("demographics", sa.Text),
        sa.Column("first_seen", TS),
        sa.Column("updated_at", TS),
    )
    op.create_table(
        "council_papers",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("oparl_url", sa.String(1024), nullable=False),
        sa.Column("body_name", sa.String(256), nullable=False, index=True),
        sa.Column("bundesland", sa.String(32)),
        sa.Column("name", sa.String(1024), nullable=False),
        sa.Column("reference", sa.String(128)),
        sa.Column("paper_type", sa.String(128)),
        sa.Column("paper_date", sa.Date, index=True),
        sa.Column("originator", sa.String(256)),
        sa.Column("matched_by", sa.String(16), nullable=False),
        sa.Column("web_url", sa.String(1024)),
        sa.Column("file_url", sa.String(1024)),
        sa.Column("first_seen", TS),
    )


def downgrade():
    for t in ("council_papers", "meta_ads", "aw_sidejobs", "aw_votes", "aw_polls", "aw_mandates"):
        op.drop_table(t)

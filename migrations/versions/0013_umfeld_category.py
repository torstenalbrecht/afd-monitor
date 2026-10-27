"""Kategorie 'Umfeld-Medium': posts.category, monitored_channels.category

Revision ID: 0013_umfeld_category
Revises: 0012_health_stats

WICHTIG: VOR dem Neustart der App ausfuehren (die App liest die neuen Spalten bei jeder Post-Abfrage):
  docker compose run --rm app alembic upgrade head
"""
import sqlalchemy as sa
from alembic import op

revision = "0013_umfeld_category"
down_revision = "0012_health_stats"
branch_labels = None
depends_on = None


def upgrade():
    # nullable ohne Default: in PostgreSQL ohne Tabellenumschreibung (schnell, auch bei grosser posts-Tabelle)
    op.add_column("posts", sa.Column("category", sa.String(16), nullable=True))
    op.add_column("monitored_channels",
                  sa.Column("category", sa.String(16), nullable=False, server_default="partei"))


def downgrade():
    op.drop_column("monitored_channels", "category")
    op.drop_column("posts", "category")

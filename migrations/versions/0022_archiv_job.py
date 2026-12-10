"""Archiv: Auftragsnummer von archive.org merken, um den fertigen Schnappschuss abzuholen

Revision ID: 0022_archiv_job
Revises: 0021_archiv_versuche
"""
import sqlalchemy as sa
from alembic import op

revision = "0022_archiv_job"
down_revision = "0021_archiv_versuche"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("post_archives", sa.Column("wayback_job", sa.String(64), nullable=True))
    # Sammel-Links "web/*/" waren nie geprueft: wieder einreichen lassen
    op.execute("""UPDATE post_archives SET archive_org_url = NULL, wayback_attempts = 0, wayback_tried_at = NULL
                  WHERE archive_org_url LIKE '%/web/*/%'""")
    op.create_index("ix_post_archives_job", "post_archives", ["wayback_job"],
                    postgresql_where=sa.text("wayback_job IS NOT NULL"))


def downgrade():
    op.drop_index("ix_post_archives_job", table_name="post_archives")
    op.drop_column("post_archives", "wayback_job")

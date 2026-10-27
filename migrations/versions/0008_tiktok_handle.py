"""Add tiktok_handle to persons

Revision ID: 0008_tiktok_handle
Revises: 0007_yt_coord_persons
Create Date: 2026-09-18
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0008_tiktok_handle"
down_revision: Union[str, None] = "0007_yt_coord_persons"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("persons", sa.Column(
        "tiktok_handle", sa.String(128), nullable=True
    ))


def downgrade() -> None:
    op.drop_column("persons", "tiktok_handle")

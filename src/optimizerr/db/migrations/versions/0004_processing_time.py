"""Files remember how long processing took.

Revision ID: 0004_processing_time
Revises: 0003_queue_order
Create Date: 2026-12-28

"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_processing_time"
down_revision = "0003_queue_order"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("media_files", sa.Column("processing_started_at", sa.Float(), nullable=True))
    op.add_column("media_files", sa.Column("processing_seconds", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("media_files", "processing_seconds")
    op.drop_column("media_files", "processing_started_at")

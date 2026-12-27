"""Workers can be paused.

Revision ID: 0002_pause_workers
Revises: 0001_initial
Create Date: 2026-12-27

"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_pause_workers"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The default is for the workers that already exist.
    op.add_column(
        "workers", sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.false())
    )


def downgrade() -> None:
    op.drop_column("workers", "paused")

"""Files have a position in the queue.

Revision ID: 0003_queue_order
Revises: 0002_pause_workers
Create Date: 2026-12-28

"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_queue_order"
down_revision = "0002_pause_workers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The defaults are for the files that already exist.
    op.add_column(
        "media_files", sa.Column("queue_position", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "media_files",
        sa.Column("needs_settle", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    # The queue used to be in the order of updated_at.
    op.execute(
        """
        UPDATE media_files SET queue_position = ranked.position
        FROM (
            SELECT id, ROW_NUMBER() OVER (ORDER BY updated_at, id) AS position FROM media_files
        ) AS ranked
        WHERE ranked.id = media_files.id
        """
    )


def downgrade() -> None:
    op.drop_column("media_files", "needs_settle")
    op.drop_column("media_files", "queue_position")

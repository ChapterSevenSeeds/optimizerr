"""Initial schema for the server/worker architecture.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-26

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "app_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("transfer_limit_kbps", sa.Integer(), nullable=False, server_default="20000"),
    )
    op.create_table(
        "notification_targets",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "workers",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("url", sa.String(length=500), nullable=False),
        sa.Column("api_key", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "media_files",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("library_name", sa.String(length=255), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("source_path", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("mtime_ns", sa.Integer(), nullable=False),
        sa.Column("duration_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("is_hdr", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_4k", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("output_path", sa.Text(), nullable=False),
        sa.UniqueConstraint("library_name", "relative_path", name="uq_media_files_identity"),
        sa.UniqueConstraint("output_path", name="uq_media_files_output_path"),
    )
    op.create_table(
        "jobs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "file_id",
            sa.Integer(),
            sa.ForeignKey("media_files.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("state", sa.String(length=30), nullable=False, server_default="queued"),
        sa.Column("processing_tries", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_string", sa.Text(), nullable=True),
        sa.Column("next_retry_at_epoch", sa.Float(), nullable=True),
        sa.Column("settle_until_epoch", sa.Float(), nullable=False, server_default="0"),
        sa.Column("needs_probe", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("current_attempt_id", sa.String(length=64), nullable=True),
        sa.Column(
            "worker_id",
            sa.Integer(),
            sa.ForeignKey("workers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at_epoch", sa.Float(), nullable=False),
        sa.Column("updated_at_epoch", sa.Float(), nullable=False),
        sa.UniqueConstraint("file_id", name="uq_jobs_file_id"),
    )
    op.create_table(
        "attempts",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "job_id",
            sa.Integer(),
            sa.ForeignKey("jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "worker_id",
            sa.Integer(),
            sa.ForeignKey("workers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("state", sa.String(length=30), nullable=False, server_default="uploading"),
        sa.Column("error_string", sa.Text(), nullable=True),
        sa.Column("started_at_epoch", sa.Float(), nullable=False),
        sa.Column("ended_at_epoch", sa.Float(), nullable=True),
    )
    op.create_index("ix_attempts_job_id", "attempts", ["job_id"])
    op.create_index("ix_attempts_worker_id", "attempts", ["worker_id"])


def downgrade() -> None:
    op.drop_index("ix_attempts_worker_id", table_name="attempts")
    op.drop_index("ix_attempts_job_id", table_name="attempts")
    op.drop_table("attempts")
    op.drop_table("jobs")
    op.drop_table("media_files")
    op.drop_table("workers")
    op.drop_table("notification_targets")
    op.drop_table("app_settings")

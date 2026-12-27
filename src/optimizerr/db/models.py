from __future__ import annotations

from sqlalchemy import (
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class AppSettings(Base):
    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transfer_limit_kbps: Mapped[int] = mapped_column(Integer, nullable=False, default=20000)
    output_dir: Mapped[str | None] = mapped_column(Text, nullable=True)


class Library(Base):
    __tablename__ = "libraries"
    __table_args__ = (
        UniqueConstraint("name", name="uq_libraries_name"),
        UniqueConstraint("path", name="uq_libraries_path"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255, collation="NOCASE"), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)

    media_files: Mapped[list[MediaFile]] = relationship(
        back_populates="library", passive_deletes=True
    )


class NotificationTarget(Base):
    __tablename__ = "notification_targets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class Worker(Base):
    __tablename__ = "workers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    api_key: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class MediaFile(Base):
    """One row per source path. The scanner bumps `revision` on any change.

    History is kept on jobs (each job stores the file revision it was created
    for). Deleting a source sets `deleted_at_epoch` instead of removing the row.
    """

    __tablename__ = "media_files"
    __table_args__ = (
        UniqueConstraint("library_id", "relative_path", name="uq_media_files_identity"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    library_id: Mapped[int] = mapped_column(
        ForeignKey("libraries.id", ondelete="CASCADE"), nullable=False
    )
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    source_path: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    mtime_ns: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    handled_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deleted_at_epoch: Mapped[float | None] = mapped_column(Float, nullable=True)

    library: Mapped[Library] = relationship(back_populates="media_files")
    jobs: Mapped[list[Job]] = relationship(back_populates="media_file")


class Job(Base):
    """One attempt to optimize one revision of a source file.

    A job snapshots the source facts it was created for so its history stays
    meaningful after the file changes. Only JobManager writes to this table.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("file_id", "file_revision", name="uq_jobs_file_revision"),
        Index("ix_jobs_state", "state"),
        Index("ix_jobs_file_id", "file_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    file_id: Mapped[int] = mapped_column(
        ForeignKey("media_files.id", ondelete="CASCADE"), nullable=False
    )
    file_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    source_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    source_mtime_ns: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    is_hdr: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    output_path: Mapped[str] = mapped_column(Text, nullable=False)
    owns_output: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    publish_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    state: Mapped[str] = mapped_column(String(30), nullable=False, default="pending")
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_string: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_after_epoch: Mapped[float | None] = mapped_column(Float, nullable=True)
    attempt_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    worker_id: Mapped[int | None] = mapped_column(
        ForeignKey("workers.id", ondelete="SET NULL"), nullable=True
    )
    created_at_epoch: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at_epoch: Mapped[float] = mapped_column(Float, nullable=False)

    media_file: Mapped[MediaFile] = relationship(back_populates="jobs")


ACTIVE_JOB_STATES = ("uploading", "transcoding", "downloading")
IN_FLIGHT_JOB_STATES = ("pending", "queued", *ACTIVE_JOB_STATES)

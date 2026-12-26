from __future__ import annotations

from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, Text, UniqueConstraint, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class AppSettings(Base):
    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transfer_limit_kbps: Mapped[int] = mapped_column(Integer, nullable=False, default=20000)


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
    __tablename__ = "media_files"
    __table_args__ = (
        UniqueConstraint("library_name", "relative_path", name="uq_media_files_identity"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    library_name: Mapped[str] = mapped_column(String(255), nullable=False)
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    source_path: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    mtime_ns: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    is_hdr: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_4k: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    output_path: Mapped[str] = mapped_column(Text, nullable=False, unique=True)

    job: Mapped[Job | None] = relationship(
        back_populates="media_file",
        uselist=False,
        cascade="all, delete-orphan",
        single_parent=True,
    )


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    file_id: Mapped[int] = mapped_column(
        ForeignKey("media_files.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    state: Mapped[str] = mapped_column(String(30), nullable=False, default="queued")
    processing_tries: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_string: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_retry_at_epoch: Mapped[float | None] = mapped_column(Float, nullable=True)
    settle_until_epoch: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    needs_probe: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    current_attempt_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    worker_id: Mapped[int | None] = mapped_column(
        ForeignKey("workers.id", ondelete="SET NULL"), nullable=True
    )
    created_at_epoch: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at_epoch: Mapped[float] = mapped_column(Float, nullable=False)

    media_file: Mapped[MediaFile] = relationship(back_populates="job")


class Attempt(Base):
    __tablename__ = "attempts"
    __table_args__ = (Index("ix_attempts_job_id", "job_id"), Index("ix_attempts_worker_id", "worker_id"))

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
    )
    worker_id: Mapped[int | None] = mapped_column(
        ForeignKey("workers.id", ondelete="SET NULL"), nullable=True
    )
    state: Mapped[str] = mapped_column(String(30), nullable=False, default="uploading")
    error_string: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at_epoch: Mapped[float] = mapped_column(Float, nullable=False)
    ended_at_epoch: Mapped[float | None] = mapped_column(Float, nullable=True)


ACTIVE_JOB_STATES = ("uploading", "transcoding", "downloading")
ACTIVE_ATTEMPT_STATES = ("uploading", "transcoding", "downloading")
TERMINAL_JOB_STATES = ("finished", "failed")

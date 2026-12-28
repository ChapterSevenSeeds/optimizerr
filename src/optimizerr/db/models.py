from __future__ import annotations

from pathlib import Path

from sqlalchemy import BigInteger, Boolean, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from optimizerr.protocol import FileVersion


class Base(DeclarativeBase):
    pass


class AppSettings(Base):
    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transfer_limit_kbps: Mapped[int] = mapped_column(Integer, nullable=False)
    scan_interval_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    # A new or changed file has to stay the same for this long before it is used.
    settle_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    # Otherwise workers get no files after a server start until the user starts them.
    start_workers_automatically: Mapped[bool] = mapped_column(Boolean, nullable=False)


class Library(Base):
    __tablename__ = "libraries"
    __table_args__ = (
        UniqueConstraint("name", name="uq_libraries_name"),
        UniqueConstraint("path", name="uq_libraries_path"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255, collation="NOCASE"), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)

    def is_available(self) -> bool:
        """False when the directory is missing or empty, like an unmounted share."""
        try:
            return any(Path(self.path).iterdir())
        except OSError:
            return False


class MediaFile(Base):
    """A video in a library. `status` is the only record of what was done with it.

    queued      new or changed, waiting for a worker
    processing  going through the flow on a worker
    finished    the flow completed or had nothing to do, or the user marked it as finished
    errored     a check or step failed, see `error`
    """

    __tablename__ = "media_files"
    __table_args__ = (
        UniqueConstraint("library_id", "relative_path", name="uq_media_files_path"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    library_id: Mapped[int] = mapped_column(
        ForeignKey("libraries.id", ondelete="CASCADE"), nullable=False
    )
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mtime_ns: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # When it was queued, finished or errored.
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
    # The order of the queue. Files keep it when they leave the queue, so it stays unique.
    queue_position: Mapped[int] = mapped_column(Integer, nullable=False)
    # False when the user queued the file again, so it does not wait for settle_seconds.
    needs_settle: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # When the latest flow started.
    processing_started_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    # How long the flow took. Only finished and errored files have it.
    processing_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)

    library: Mapped[Library] = relationship(lazy="joined")

    @property
    def source(self) -> Path:
        return Path(self.library.path, self.relative_path)

    @property
    def version(self) -> FileVersion:
        return FileVersion(
            file_id=self.id,
            size_bytes=self.size_bytes,
            mtime_ns=self.mtime_ns,
            name=self.source.name,
        )


class Worker(Base):
    __tablename__ = "workers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    api_key: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Finishes its current file, but gets no new ones.
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False)


class NotificationTarget(Base):
    __tablename__ = "notification_targets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)

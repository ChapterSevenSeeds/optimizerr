from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from .models import AppSettings, Base

log = logging.getLogger(f"optimizerr.{__name__}")


def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


def sync_database_url(db_path: Path) -> str:
    return f"sqlite:///{db_path.resolve().as_posix()}"


def async_database_url(db_path: Path) -> str:
    return f"sqlite+aiosqlite:///{db_path.resolve().as_posix()}"


def _alembic_config(db_path: Path) -> AlembicConfig:
    script_location = Path(__file__).resolve().parent / "migrations"
    config = AlembicConfig()
    config.set_main_option("script_location", str(script_location))
    config.set_main_option("sqlalchemy.url", sync_database_url(db_path))
    return config


def run_migrations(db_path: Path) -> None:
    """Apply all Alembic migrations to the database."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(_alembic_config(db_path), "head")
    log.info("Database schema is up to date")


class DatabaseManager:
    """Owns the async SQLAlchemy engine/session factory and Alembic migrations."""

    def __init__(self, engine: AsyncEngine, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.engine = engine
        self.session_factory = session_factory

    @classmethod
    async def open(cls, db_path: Path) -> DatabaseManager:
        db_path = db_path.expanduser().resolve()
        run_migrations(db_path)

        engine = create_async_engine(async_database_url(db_path), poolclass=NullPool)
        event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        manager = cls(engine, session_factory)
        await manager._ensure_seed_data()
        return manager

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.session_factory() as session:
            try:
                yield session
            except BaseException:
                await session.rollback()
                raise

    async def _ensure_seed_data(self) -> None:
        async with self.session() as session:
            if await session.get(AppSettings, 1) is None:
                session.add(
                    AppSettings(
                        id=1,
                        transfer_limit_kbps=20000,
                        scan_interval_seconds=300,
                        settle_seconds=10,
                        start_workers_automatically=True,
                    )
                )
            await session.commit()

    async def app_settings(self) -> AppSettings:
        async with self.session() as session:
            return await session.get_one(AppSettings, 1)

    async def close(self) -> None:
        await self.engine.dispose()


__all__ = ["Base", "DatabaseManager", "run_migrations", "sync_database_url"]

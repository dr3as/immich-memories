"""SQLite engine, startup validation and forward-only migration runner."""

from __future__ import annotations

import fcntl
import os
import re
import sqlite3
import stat
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import URL, Connection
from sqlalchemy.exc import SQLAlchemyError

_FILENAME = "immich-memories.db"
_DATA_SETTING = "IMMICH_MEMORIES_DATA_DIR"
_PRIVATE_MODE = 0o600
_BACKUP_RETENTION = 3
_BACKUP_NAME = re.compile(r"[0-9]{8}T[0-9]{12}Z-immich-memories-[a-z0-9_]+\.db")
_MIGRATIONS = Path(__file__).with_name("migrations")
_VERSION_TABLE = "alembic_version"


class DatabaseStartupError(RuntimeError):
    """Sanitized startup failure suitable for Uvicorn's error log."""


def _open_regular(path: Path, flags: int = os.O_RDONLY) -> int:
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, _PRIVATE_MODE)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError("Database path must be a regular file")
    return fd


def _sidecars(database: Path, *, fix_mode: bool) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            fd = _open_regular(database.with_name(database.name + suffix))
        except FileNotFoundError:
            continue
        try:
            if fix_mode and stat.S_IMODE(os.fstat(fd).st_mode) != _PRIVATE_MODE:
                os.fchmod(fd, _PRIVATE_MODE)
        finally:
            os.close(fd)


def _compare_usernames(left: str, right: str) -> int:
    left, right = left.casefold(), right.casefold()
    return (left > right) - (left < right)


def _configure_connection(dbapi_connection: sqlite3.Connection, _: object) -> None:
    dbapi_connection.create_collation("UNICODE_NOCASE", _compare_usernames)
    with closing(dbapi_connection.cursor()) as cursor:
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        if cursor.fetchone() != ("wal",):
            raise sqlite3.OperationalError("SQLite WAL mode is required")
        cursor.execute("PRAGMA synchronous=NORMAL")


def create_database_engine(data_dir: Path) -> Engine:
    """Return a SQLite engine for an already provisioned database."""

    engine = create_engine(
        URL.create(
            "sqlite+pysqlite",
            database=(data_dir.absolute() / _FILENAME).as_uri(),
            query={"mode": "rw", "uri": "true"},
        ),
        hide_parameters=True,
    )
    event.listen(engine, "connect", _configure_connection)
    return engine


def migration_config(connection: Connection | None = None) -> Config:
    """Build Alembic configuration without an ini file."""

    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS).replace("%", "%%"))
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def _read_revisions(database: Path) -> tuple[str, ...]:
    # A checkpointed database can be inspected without creating WAL sidecars.
    # If a WAL exists, read it so an uncheckpointed revision is still visible.
    has_wal = database.with_name(database.name + "-wal").exists()
    options = "?mode=ro" if has_wal else "?mode=ro&immutable=1"
    with closing(sqlite3.connect(database.as_uri() + options, uri=True)) as reader:
        version_table = reader.execute(
            "SELECT name FROM sqlite_schema WHERE type = ? AND name = ?",
            ("table", _VERSION_TABLE),
        ).fetchone()
        if version_table is None:
            return ()
        return tuple(row[0] for row in reader.execute("SELECT version_num FROM alembic_version"))


def _backup(database: Path) -> None:
    directory = database.parent / "backups"
    directory.mkdir(mode=0o700, exist_ok=True)
    dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(dir_fd, 0o700)
    finally:
        os.close(dir_fd)

    fd, filename = tempfile.mkstemp(prefix=".immich-memories-", suffix=".tmp", dir=directory)
    temporary = Path(filename)
    # Time in UTC plus the unique tempfile suffix gives sortable names.
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    final = directory / (
        stamp + "-" + temporary.name.removeprefix(".").removesuffix(".tmp") + ".db"
    )
    try:
        try:
            os.fchmod(fd, _PRIVATE_MODE)
        finally:
            os.close(fd)
        with (
            closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as source,
            closing(sqlite3.connect(temporary)) as target,
        ):
            source.backup(target)
        temporary.rename(final)
    finally:
        temporary.unlink(missing_ok=True)

    backups = sorted(
        (path for path in directory.iterdir() if _BACKUP_NAME.fullmatch(path.name)), reverse=True
    )
    for old in backups[_BACKUP_RETENTION:]:
        old.unlink()


def _migrate(data_dir: Path, database: Path, fd: int) -> None:
    # SQLite uses POSIX byte-range locks. flock serializes app startups separately.
    fcntl.flock(fd, fcntl.LOCK_EX)
    _sidecars(database, fix_mode=False)
    script = ScriptDirectory.from_config(migration_config())
    head = script.get_current_head()
    if head is None:
        raise DatabaseStartupError("No SQLite migration is packaged with this app.")
    known = {revision.revision for revision in script.iterate_revisions("head", "base")}
    revisions = _read_revisions(database)
    if len(revisions) > 1 or any(revision not in known for revision in revisions):
        raise DatabaseStartupError(
            "Database revision is unknown or newer than this app. Use a compatible version."
        )

    os.fchmod(fd, _PRIVATE_MODE)
    _sidecars(database, fix_mode=True)
    engine = create_database_engine(data_dir)
    try:
        with engine.begin() as connection:
            if revisions == (head,):
                return
            # Lock writers while backing up via a second read-only SQLite connection.
            # The explicit transaction also makes SQLite DDL roll back on failure.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            has_existing_schema = connection.exec_driver_sql(
                "SELECT 1 FROM sqlite_schema WHERE name <> ? AND name NOT GLOB 'sqlite_*' LIMIT 1",
                (_VERSION_TABLE,),
            ).first()
            if has_existing_schema is not None:
                _backup(database)
            command.upgrade(migration_config(connection), "head")
    finally:
        engine.dispose()


def initialize_database(data_dir: Path) -> None:
    """Validate, provision and upgrade the database before the app starts."""

    data_dir = data_dir.absolute()
    database = data_dir / _FILENAME
    try:
        if not data_dir.is_dir() or not os.access(data_dir, os.W_OK | os.X_OK):
            raise OSError("Data directory is missing or not writable")
        try:
            fd = _open_regular(database, os.O_CREAT | os.O_EXCL | os.O_RDWR)
        except FileExistsError:
            fd = _open_regular(database)
        try:
            _migrate(data_dir, database, fd)
        finally:
            os.close(fd)
    except (OSError, sqlite3.Error, SQLAlchemyError, CommandError):
        pass
    else:
        return
    raise DatabaseStartupError(
        f"Could not initialize SQLite. Check {_DATA_SETTING} and its database permissions."
    )

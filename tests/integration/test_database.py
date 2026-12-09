import os
import shutil
import sqlite3
import stat
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.exc import IntegrityError, OperationalError

from app import database as database_package
from app.database import (
    DatabaseStartupError,
    create_database_engine,
    initialize_database,
    migration_config,
)
from app.database.schema import (
    exclusions,
    export_jobs,
    export_profiles,
    instance,
    metadata,
    normalize_username,
    review_items,
    review_runs,
    selected_people,
    settings,
    users,
)

_FIXTURE_HASH = "synthetic-hash"
_FILENAME = "immich-memories.db"
_ID = UUID("3f2b8c1e-5d4a-4b7e-9c2f-1a6d8e0b4c71")


def test_upgrade_to_head_idempotent_and_no_metadata_diff(tmp_path: Path) -> None:
    initialize_database(tmp_path)
    first = (tmp_path / _FILENAME).read_bytes()
    initialize_database(tmp_path)
    assert (tmp_path / _FILENAME).read_bytes() == first
    assert not (tmp_path / "backups").exists()

    engine = create_database_engine(tmp_path)
    try:
        with engine.connect() as connection:
            config = migration_config(connection)
            assert MigrationContext.configure(connection).get_current_revision() == (
                ScriptDirectory.from_config(config).get_current_head()
            )
            command.check(config)
            assert compare_metadata(MigrationContext.configure(connection), metadata) == []
    finally:
        engine.dispose()


def test_engine_cannot_create_an_unprovisioned_file(tmp_path: Path) -> None:
    engine = create_database_engine(tmp_path)
    try:
        with pytest.raises(OperationalError), engine.connect():
            pytest.fail("Unprovisioned database unexpectedly opened")
        assert not (tmp_path / _FILENAME).exists()
    finally:
        engine.dispose()


def test_private_files_and_pragmas_on_multiple_connections(tmp_path: Path) -> None:
    previous = os.umask(0)
    try:
        initialize_database(tmp_path)
        engine = create_database_engine(tmp_path)
        try:
            with engine.begin() as first, engine.connect() as second:
                for connection in (first, second):
                    for query, expected in (
                        ("PRAGMA foreign_keys", 1),
                        ("PRAGMA journal_mode", "wal"),
                        ("PRAGMA busy_timeout", 5000),
                        ("PRAGMA synchronous", 1),
                    ):
                        assert connection.exec_driver_sql(query).scalar_one() == expected
                for suffix in ("", "-wal", "-shm"):
                    assert stat.S_IMODE((tmp_path / (_FILENAME + suffix)).stat().st_mode) == 0o600
                with pytest.raises(IntegrityError):
                    second.execute(
                        export_jobs.insert().values(id=_ID, created_by=999, settings_snapshot={})
                    )
        finally:
            engine.dispose()
    finally:
        os.umask(previous)


def test_constraints_and_storage_types(tmp_path: Path) -> None:
    initialize_database(tmp_path)
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            db.execute(
                users.insert().values(
                    username="Fixture",
                    username_key=normalize_username("Fixture"),
                    password_hash=_FIXTURE_HASH,
                    role="admin",
                )
            )
            with pytest.raises(IntegrityError):
                db.execute(
                    users.insert().values(
                        username="other",
                        username_key="other",
                        password_hash=_FIXTURE_HASH,
                        role="owner",
                    )
                )
            db.execute(instance.insert().values(id=1, immich_user_id=_ID))
            with pytest.raises(IntegrityError):
                db.execute(instance.insert().values(id=2, immich_user_id=_ID))
            db.execute(settings.insert().values(user_id=1))
            preferences = db.execute(sa.select(settings)).mappings().one()
            assert preferences["user_id"] == 1
            assert preferences["prefer_edited"] is True
            assert all(
                preferences[key] is False
                for key in ("keep_capture_datetime", "keep_camera", "keep_gps")
            )
            invalid_jobs: tuple[dict[str, object], ...] = (
                {"status": "unexpected"},
                {"output_filename": "/private/export.zip"},
                {"settings_snapshot": []},
            )
            for fields in invalid_jobs:
                with pytest.raises(IntegrityError):
                    db.execute(
                        export_jobs.insert().values(
                            {"id": _ID, "created_by": 1, "settings_snapshot": {}} | fields
                        )
                    )
            timestamp = datetime(2026, 12, 6, 13, tzinfo=timezone(timedelta(hours=1)))
            db.execute(exclusions.insert().values(user_id=1, asset_id=_ID, created_at=timestamp))
            assert db.execute(sa.select(exclusions.c.created_at)).scalar_one() == datetime(
                2026, 12, 6, 12, tzinfo=UTC
            )
            assert db.exec_driver_sql("SELECT asset_id FROM exclusions").scalar_one() == str(_ID)
    finally:
        engine.dispose()


@pytest.mark.parametrize("wal", [False, True])
def test_unknown_revision_refuses_without_changing_database(tmp_path: Path, wal: bool) -> None:
    database = tmp_path / _FILENAME
    with closing(sqlite3.connect(database)) as fixture:
        if wal:
            fixture.execute("PRAGMA journal_mode=WAL")
        fixture.execute("CREATE TABLE alembic_version (version_num TEXT NOT NULL)")
        fixture.execute("INSERT INTO alembic_version VALUES (?)", ("9999_future",))
        fixture.commit()
    before = database.read_bytes()
    original_mode = database.stat().st_mode
    with pytest.raises(DatabaseStartupError, match="unknown or newer"):
        initialize_database(tmp_path)
    assert database.read_bytes() == before
    assert database.stat().st_mode == original_mode
    assert not (tmp_path / (_FILENAME + "-wal")).exists()
    assert not (tmp_path / "backups").exists()


def test_unwritable_data_directory_is_sanitized(tmp_path: Path) -> None:
    data_dir = tmp_path / "synthetic-private-directory"
    data_dir.mkdir(mode=0o500)
    try:
        with pytest.raises(DatabaseStartupError, match="IMMICH_MEMORIES_DATA_DIR") as caught:
            initialize_database(data_dir)
        assert str(data_dir) not in str(caught.value)
        assert caught.value.__context__ is None
    finally:
        data_dir.chmod(0o700)


def test_pending_migration_backs_up_committed_wal_data_and_prunes(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    for index in range(4):
        (backups / f"2000010{index + 1}T000000000000Z-immich-memories-fixture.db").touch()
    unrelated = backups / "keep-this-file"
    unrelated.touch()
    with closing(sqlite3.connect(tmp_path / _FILENAME)) as source:
        source.execute("PRAGMA journal_mode=WAL")
        source.execute("PRAGMA wal_autocheckpoint=0")
        source.execute("CREATE TABLE prior_data (value TEXT)")
        source.execute("INSERT INTO prior_data VALUES (?)", ("synthetic",))
        source.commit()
        assert (tmp_path / (_FILENAME + "-wal")).stat().st_size > 0
        initialize_database(tmp_path)

    copies = sorted(backups.glob("*.db"))
    assert len(copies) == 3
    assert unrelated.exists()
    latest = copies[-1]
    assert stat.S_IMODE(latest.stat().st_mode) == 0o600
    assert stat.S_IMODE(backups.stat().st_mode) == 0o700
    with closing(sqlite3.connect(latest)) as restored:
        assert restored.execute("SELECT value FROM prior_data").fetchone() == ("synthetic",)
        assert not restored.execute(
            "SELECT name FROM sqlite_schema WHERE name = ?", ("users",)
        ).fetchone()
    with closing(sqlite3.connect(tmp_path / _FILENAME)) as migrated:
        assert migrated.execute("SELECT value FROM prior_data").fetchone() == ("synthetic",)
        assert migrated.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "0007_saved_searches",
        )


@pytest.mark.parametrize("duplicate", ["fixture", "\uff26ixture"])
def test_normalized_username_keys_are_unique(tmp_path: Path, duplicate: str) -> None:
    initialize_database(tmp_path)
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            db.execute(
                users.insert().values(
                    username="Fixture",
                    username_key=normalize_username("Fixture"),
                    password_hash=_FIXTURE_HASH,
                    role="user",
                )
            )
            with pytest.raises(IntegrityError, match=r"users\.username_key"):
                db.execute(
                    users.insert().values(
                        username=duplicate,
                        username_key=normalize_username(duplicate),
                        password_hash=_FIXTURE_HASH,
                        role="user",
                    )
                )
            assert db.execute(sa.select(users.c.username, users.c.username_key)).one() == (
                "Fixture",
                "fixture",
            )
    finally:
        engine.dispose()


def test_sqlite_maintenance_needs_no_application_hooks(tmp_path: Path) -> None:
    initialize_database(tmp_path)
    with closing(sqlite3.connect(tmp_path / _FILENAME)) as db:
        db.execute(
            "INSERT INTO users (username, username_key, password_hash, role) VALUES (?, ?, ?, ?)",
            ("Fixture", normalize_username("Fixture"), _FIXTURE_HASH, "user"),
        )
        db.commit()
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        db.execute("VACUUM")
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def test_startup_logs_only_the_exception_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    original_error = PermissionError(13, "sensitive fixture diagnostic", str(tmp_path / _FILENAME))

    def fail_open(path: Path, flags: int) -> int:
        raise original_error

    monkeypatch.setattr(database_package, "_open_regular", fail_open)
    with pytest.raises(DatabaseStartupError, match="IMMICH_MEMORIES_DATA_DIR") as caught:
        initialize_database(tmp_path)
    assert caught.value.__context__ is None
    assert caplog.messages == ["SQLite initialization failed (PermissionError)"]
    assert caplog.records[0].levelname == "ERROR"
    assert caplog.records[0].exc_info is None
    assert str(tmp_path) not in caplog.text


def test_pending_migrations_roll_back_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    initialize_database(data)
    with closing(sqlite3.connect(data / _FILENAME)) as db:
        db.execute(
            "INSERT INTO users (id, username, username_key, password_hash, role) "
            "VALUES (?, ?, ?, ?, ?)",
            (1, "Fixture", "fixture", _FIXTURE_HASH, "user"),
        )
        db.execute("INSERT INTO settings (user_id) VALUES (?)", (1,))
        db.commit()
    migrations = tmp_path / "migrations"
    shutil.copytree(Path(database_package.__file__).with_name("migrations"), migrations)
    monkeypatch.setattr(database_package, "_MIGRATIONS", migrations)
    versions = migrations / "versions"
    (versions / "r0008_fixture.py").write_text(
        """import sqlalchemy as sa
from alembic import op

revision = "0008_fixture"
down_revision = "0007_saved_searches"

def upgrade():
    op.create_table("fixture_first", sa.Column("id", sa.Integer, primary_key=True))
    settings = sa.table("settings", sa.column("keep_camera", sa.Boolean))
    op.execute(settings.update().values(keep_camera=True))
"""
    )
    (versions / "r0009_fixture.py").write_text(
        """import sqlalchemy as sa
from alembic import op

revision = "0009_fixture"
down_revision = "0008_fixture"

def upgrade():
    op.create_table("fixture_second", sa.Column("id", sa.Integer, primary_key=True))
    op.create_table("settings", sa.Column("id", sa.Integer, primary_key=True))
"""
    )

    with pytest.raises(DatabaseStartupError, match="IMMICH_MEMORIES_DATA_DIR"):
        initialize_database(data)

    with closing(sqlite3.connect(data / _FILENAME)) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchall() == [
            ("0007_saved_searches",)
        ]
        assert db.execute(
            "SELECT keep_camera FROM settings WHERE user_id = ?", (1,)
        ).fetchone() == (0,)
        assert (
            db.execute(
                "SELECT name FROM sqlite_schema WHERE name IN (?, ?)",
                ("fixture_first", "fixture_second"),
            ).fetchall()
            == []
        )


def test_migration_creates_no_user_settings(tmp_path: Path) -> None:
    initialize_database(tmp_path)
    with closing(sqlite3.connect(tmp_path / _FILENAME)) as db:
        assert db.execute("SELECT user_id FROM settings").fetchall() == []


def test_private_rows_are_unique_per_user_and_cascade_on_delete(tmp_path: Path) -> None:
    initialize_database(tmp_path)
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            for user_id, username in ((1, "first"), (2, "second")):
                db.execute(
                    users.insert().values(
                        id=user_id,
                        username=username,
                        username_key=username,
                        password_hash=_FIXTURE_HASH,
                        role="user",
                    )
                )
                db.execute(settings.insert().values(user_id=user_id))
                db.execute(exclusions.insert().values(user_id=user_id, asset_id=_ID))
                db.execute(
                    export_profiles.insert().values(
                        user_id=user_id, name="Fixture", jpeg_quality=90
                    )
                )

            with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
                db.execute(exclusions.insert().values(user_id=1, asset_id=_ID))
            with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
                db.execute(
                    export_profiles.insert().values(user_id=1, name="Fixture", jpeg_quality=90)
                )
            for table in (settings, exclusions, export_profiles):
                assert db.execute(
                    sa.select(table.c.user_id).order_by(table.c.user_id)
                ).scalars().all() == [1, 2]

            db.execute(users.delete().where(users.c.id == 1))
            for table in (settings, exclusions, export_profiles):
                assert db.execute(sa.select(table.c.user_id)).scalars().all() == [2]
    finally:
        engine.dispose()


def test_export_jobs_restrict_user_deletion(tmp_path: Path) -> None:
    initialize_database(tmp_path)
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            db.execute(
                users.insert().values(
                    id=1,
                    username="fixture",
                    username_key="fixture",
                    password_hash=_FIXTURE_HASH,
                    role="user",
                )
            )
            db.execute(settings.insert().values(user_id=1))
            db.execute(export_jobs.insert().values(id=_ID, created_by=1, settings_snapshot={}))
            with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
                db.execute(users.delete().where(users.c.id == 1))
            assert db.execute(sa.select(users.c.id)).scalar_one() == 1
            assert db.execute(sa.select(settings.c.user_id)).scalar_one() == 1
            assert db.execute(sa.select(export_jobs.c.created_by)).scalar_one() == 1
    finally:
        engine.dispose()


def test_selected_people_upgrades_existing_r0002_and_cascades(tmp_path: Path) -> None:
    (tmp_path / _FILENAME).touch(mode=0o600)
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            command.upgrade(migration_config(db), "0002_sessions")
            db.execute(
                users.insert().values(
                    id=1,
                    username="Fixture",
                    username_key="fixture",
                    password_hash=_FIXTURE_HASH,
                    role="user",
                )
            )
            db.execute(settings.insert().values(user_id=1))
        initialize_database(tmp_path)
        with engine.begin() as db:
            assert db.scalar(sa.select(users.c.username)) == "Fixture"
            assert db.scalar(sa.select(settings.c.user_id)) == 1
            assert db.execute(sa.select(selected_people)).first() is None
            db.execute(selected_people.insert().values(user_id=1, person_id=_ID, position=0))
            assert db.scalar(sa.select(selected_people.c.person_id)) == _ID
            with pytest.raises(IntegrityError):
                db.execute(
                    selected_people.insert().values(user_id=1, person_id=UUID(int=1), position=25)
                )
            with pytest.raises(IntegrityError):
                db.execute(
                    selected_people.insert().values(user_id=1, person_id=UUID(int=1), position=0)
                )
            db.execute(users.delete().where(users.c.id == 1))
            assert db.execute(sa.select(selected_people)).first() is None
    finally:
        engine.dispose()


def test_review_migration_preserves_existing_r0003_data(tmp_path: Path) -> None:
    (tmp_path / _FILENAME).touch(mode=0o600)
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            command.upgrade(migration_config(db), "0003_selected_people")
            db.execute(
                users.insert().values(
                    id=1,
                    username="Fixture",
                    username_key="fixture",
                    password_hash=_FIXTURE_HASH,
                    role="user",
                )
            )
            db.execute(selected_people.insert().values(user_id=1, person_id=_ID, position=0))
        initialize_database(tmp_path)
        with engine.connect() as db:
            assert MigrationContext.configure(db).get_current_revision() == "0007_saved_searches"
            assert db.scalar(sa.select(selected_people.c.person_id)) == _ID
            assert db.execute(review_runs.select()).first() is None
            assert db.execute(review_items.select()).first() is None
    finally:
        engine.dispose()


def test_saved_search_migration_preserves_run_items_and_exports(tmp_path: Path) -> None:
    (tmp_path / _FILENAME).touch(mode=0o600)
    engine = create_database_engine(tmp_path)
    asset_id = UUID(int=2)
    job_id = UUID(int=3)
    try:
        with engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            command.upgrade(migration_config(db), "0006_export_asset_failures")
            db.execute(
                users.insert().values(
                    id=1,
                    username="Fixture",
                    username_key="fixture",
                    password_hash=_FIXTURE_HASH,
                    role="user",
                )
            )
            db.exec_driver_sql(
                "INSERT INTO review_runs "
                "(id, user_id, month, exclude_current_year, person_ids, stop_reason, "
                "created_at, random_seed) "
                "VALUES (?,1,1,1,?,'complete','2024-01-01',?)",
                (str(_ID), f'["{asset_id}"]', str(_ID)),
            )
            db.execute(
                review_items.insert().values(
                    run_id=_ID,
                    asset_id=asset_id,
                    position=0,
                    local_date_time=datetime(2024, 1, 1),
                    year=2024,
                    people=[],
                    selected=False,
                )
            )
            db.execute(export_jobs.insert().values(id=job_id, created_by=1, settings_snapshot={}))
        initialize_database(tmp_path)
        with engine.begin() as db:
            preserved = db.execute(sa.select(review_items)).one()
            assert (preserved.run_id, preserved.asset_id, preserved.selected) == (
                _ID,
                asset_id,
                False,
            )
            prior = db.execute(sa.select(review_runs)).one()
            assert prior.id == _ID and prior.name is None and prior.moment_minutes is None
            assert db.scalar(sa.select(export_jobs.c.id)) == job_id
            assert db.scalar(sa.select(export_jobs.c.review_run_id)) is None
            db.execute(review_runs.insert().values(dict(prior._mapping, id=UUID(int=4))))
            db.execute(review_runs.delete().where(review_runs.c.id == _ID))
            assert db.execute(sa.select(review_items)).first() is None
            assert db.scalar(sa.select(sa.func.count()).select_from(review_runs)) == 1
            assert db.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
    finally:
        engine.dispose()

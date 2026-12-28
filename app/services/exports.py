"""Create owner-scoped export jobs and manage their private archive files."""

import asyncio
import logging
import os
import stat
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from random import SystemRandom
from typing import Any, BinaryIO
from uuid import UUID, uuid4
from zipfile import ZIP_STORED, ZipFile

from sqlalchemy import Select, or_, select
from sqlalchemy.engine import Connection, Engine, Row

from app.config import Settings
from app.database.schema import (
    export_asset_failures,
    export_jobs,
    export_profiles,
    review_items,
    review_runs,
)
from app.services.identity import ImmichIdentityError, require_immich_identity
from app.services.imaging import ImageProcessingError, MetadataChoices, process_jpeg
from app.services.immich import ImmichClient, ImmichError, ImmichResponseTooLargeError
from app.services.profiles import DEFAULT_PROFILE, Profile, metadata_choices, owned_profile
from app.services.review import owned_run

_ACTIVE = ("queued", "running")
_TTL = timedelta(hours=24)
_DOWNLOADABLE = ("done", "completed")
_logger = logging.getLogger(__name__)


class ExportRequestError(ValueError):
    """An export cannot be queued."""


class _StoppedError(Exception):
    """The job was cancelled, deleted or expired."""


class _ByteLimitError(Exception):
    """The ZIP would exceed the configured limit."""


@dataclass(frozen=True, slots=True)
class _Plan:
    id: UUID
    assets: tuple[UUID, ...]
    profile: Profile
    metadata: MetadataChoices


@dataclass(frozen=True, slots=True)
class AssetFailure:
    asset_id: UUID
    reason: str


@dataclass(frozen=True, slots=True)
class ExportInfo:
    id: UUID
    status: str
    total: int
    processed: int
    failed: int
    failure: str | None
    review_run_id: UUID | None
    source_available: bool
    created_at: datetime
    expires_at: datetime | None
    expired: bool
    output_bytes: int | None
    profile_name: str | None
    asset_failures: tuple[AssetFailure, ...] = ()

    @property
    def active(self) -> bool:
        return self.status in _ACTIVE

    @property
    def downloadable(self) -> bool:
        return self.status in _DOWNLOADABLE

    @property
    def available(self) -> bool:
        return self.downloadable and not self.expired

    @property
    def exported(self) -> int:
        return self.processed - self.failed

    @property
    def estimated_bytes(self) -> int | None:
        """Project the final ZIP size from the photos written so far."""
        if not self.active or not self.output_bytes or not self.exported:
            return None
        return self.output_bytes * (self.total - self.failed) // self.exported


def _owned_jobs(user_id: int) -> Select[Any]:
    return select(
        export_jobs,
        select(review_runs.c.id)
        .where(review_runs.c.id == export_jobs.c.review_run_id, review_runs.c.user_id == user_id)
        .exists()
        .label("source_available"),
    ).where(export_jobs.c.created_by == user_id)


def _export_info(row: Row[Any], now: datetime) -> ExportInfo:
    return ExportInfo(
        id=row.id,
        status=row.status,
        total=row.total,
        processed=row.processed,
        failed=row.failed,
        failure=row.failure,
        review_run_id=row.review_run_id,
        source_available=row.source_available,
        created_at=row.created_at,
        expires_at=row.expires_at,
        expired=row.expires_at is None or row.expires_at <= now,
        output_bytes=row.output_bytes,
        profile_name=row.settings_snapshot.get("profile", {}).get("name"),
    )


def remove_user_exports(db: Connection, directory: Path, user_id: int) -> None:
    owned = export_jobs.c.created_by == user_id
    for job_id in db.scalars(select(export_jobs.c.id).where(owned)):
        _remove_files(directory, job_id)
    db.execute(export_jobs.delete().where(owned))


def _remove_files(directory: Path, job_id: UUID) -> None:
    for suffix in (".zip", ".part"):
        (directory / (str(job_id) + suffix)).unlink(missing_ok=True)


def _prepare(
    engine: Engine,
    user_id: int,
    run_id: UUID,
    profile_id: int | None,
) -> _Plan:
    now = datetime.now(UTC)
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        run = owned_run(db, user_id, run_id)
        if run is None:
            raise ExportRequestError("This review run is unavailable.")
        active = db.scalar(
            select(export_jobs.c.id)
            .where(export_jobs.c.created_by == user_id, export_jobs.c.status.in_(_ACTIVE))
            .limit(1)
        )
        if active is not None:
            raise ExportRequestError("You already have an active export.")
        if profile_id is None:
            existing = db.scalar(
                select(export_profiles.c.id).where(export_profiles.c.user_id == user_id).limit(1)
            )
            if existing is not None:
                raise ExportRequestError("Choose one of your export profiles.")
            db.execute(
                export_profiles.insert().values(user_id=user_id, **DEFAULT_PROFILE.model_dump())
            )
            profile = DEFAULT_PROFILE
        else:
            owned = owned_profile(db, user_id, profile_id)
            if owned is None:
                raise ExportRequestError("This export profile is unavailable.")
            profile = owned
        assets = list(
            db.scalars(
                select(review_items.c.asset_id)
                .where(review_items.c.run_id == run_id, review_items.c.selected.is_(True))
                .order_by(review_items.c.local_date_time.desc(), review_items.c.position)
            )
        )
        if not assets:
            raise ExportRequestError("Select at least one photo before exporting.")
        if profile.randomize_order:
            SystemRandom().shuffle(assets)
        if profile.max_photos is not None:
            assets = assets[: profile.max_photos]
        metadata = metadata_choices(db, user_id)
        job_id = uuid4()
        db.execute(
            export_jobs.insert().values(
                id=job_id,
                created_by=user_id,
                review_run_id=run_id,
                total=len(assets),
                created_at=now,
                expires_at=now + _TTL,
                settings_snapshot={"profile": profile.model_dump(), "metadata": asdict(metadata)},
            )
        )
        return _Plan(job_id, tuple(assets), profile, metadata)


def allows_failure_preview(engine: Engine, user_id: int, job_id: UUID, asset_id: UUID) -> bool:
    with engine.connect() as db:
        return (
            db.scalar(
                select(export_asset_failures.c.asset_id)
                .join(export_jobs, export_jobs.c.id == export_asset_failures.c.job_id)
                .where(
                    export_jobs.c.id == job_id,
                    export_jobs.c.created_by == user_id,
                    export_jobs.c.expires_at > datetime.now(UTC),
                    export_asset_failures.c.asset_id == asset_id,
                )
            )
            is not None
        )


class ExportManager:
    def __init__(self, settings: Settings, engine: Engine) -> None:
        self.directory = settings.data_dir / "exports"
        self.engine = engine
        self._limit = settings.max_export_bytes
        self._pixels = settings.max_image_pixels
        self._slots = asyncio.Semaphore(1)
        self._tasks: set[asyncio.Task[None]] = set()
        self._pending: set[asyncio.Task[UUID]] = set()

    async def start(
        self, client: ImmichClient, user_id: int, run_id: UUID, profile_id: int | None
    ) -> UUID:
        async def enqueue() -> UUID:
            await asyncio.to_thread(self.cleanup)
            plan = await asyncio.to_thread(_prepare, self.engine, user_id, run_id, profile_id)
            task = asyncio.create_task(self._run(client, plan))
            self._tasks.add(task)
            task.add_done_callback(self._job_done)
            return plan.id

        pending = asyncio.create_task(enqueue())
        self._pending.add(pending)
        pending.add_done_callback(self._queue_done)
        return await asyncio.shield(pending)

    def _queue_done(self, task: asyncio.Task[UUID]) -> None:
        self._pending.discard(task)
        if not task.cancelled():
            task.exception()

    def _job_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            _logger.error("Export task failed (%s)", type(error).__name__)

    def startup(self) -> None:
        self.directory.mkdir(mode=0o700, exist_ok=True)
        if self.directory.is_symlink() or not self.directory.is_dir():
            raise OSError("The export directory must be a real directory.")
        self.directory.chmod(0o700)
        with self.engine.begin() as db:
            interrupted = export_jobs.c.status.in_(_ACTIVE)
            for job_id in db.scalars(select(export_jobs.c.id).where(interrupted)):
                _remove_files(self.directory, job_id)
            db.execute(
                export_jobs.update()
                .where(interrupted)
                .values(
                    status="failed",
                    failure="The server restarted before this export finished.",
                    finished_at=datetime.now(UTC),
                )
            )
        for partial in self.directory.glob("*.part"):
            partial.unlink()
        self.cleanup()

    def cleanup(self) -> None:
        """Remove expired archives and failed-photo IDs, but keep the history entries."""
        now = datetime.now(UTC)
        with self.engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            expired = export_jobs.c.expires_at <= now
            active = export_jobs.c.status.in_(_ACTIVE)
            unswept = or_(active, export_jobs.c.output_filename.is_not(None))
            for job_id in db.scalars(select(export_jobs.c.id).where(expired, unswept)):
                _remove_files(self.directory, job_id)
            db.execute(
                export_jobs.update()
                .where(expired, active)
                .values(
                    status="failed",
                    failure="The export expired before it finished.",
                    finished_at=now,
                )
            )
            db.execute(export_jobs.update().where(expired, unswept).values(output_filename=None))
            db.execute(
                export_asset_failures.delete().where(
                    export_asset_failures.c.job_id.in_(select(export_jobs.c.id).where(expired))
                )
            )

    async def shutdown(self) -> None:
        await asyncio.gather(*self._pending, return_exceptions=True)
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def info(self, user_id: int, job_id: UUID) -> ExportInfo | None:
        now = datetime.now(UTC)
        with self.engine.connect() as db:
            row = db.execute(_owned_jobs(user_id).where(export_jobs.c.id == job_id)).first()
            if row is None:
                return None
            job = _export_info(row, now)
            if job.expired:
                return job
            failures = tuple(
                AssetFailure(asset_id, reason)
                for asset_id, reason in db.execute(
                    select(export_asset_failures.c.asset_id, export_asset_failures.c.reason)
                    .where(export_asset_failures.c.job_id == job_id)
                    .order_by(export_asset_failures.c.asset_id)
                )
            )
        return replace(job, asset_failures=failures)

    def history(self, user_id: int) -> tuple[ExportInfo, ...]:
        now = datetime.now(UTC)
        newest_first = (export_jobs.c.created_at.desc(), export_jobs.c.id)
        with self.engine.connect() as db:
            rows = db.execute(_owned_jobs(user_id).order_by(*newest_first))
            return tuple(_export_info(row, now) for row in rows)

    def delete(self, user_id: int, job_id: UUID) -> bool:
        """Delete a finished export and its archive. Active jobs must be cancelled first."""
        with self.engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            deleted = db.scalar(
                export_jobs.delete()
                .where(
                    export_jobs.c.id == job_id,
                    export_jobs.c.created_by == user_id,
                    export_jobs.c.status.not_in(_ACTIVE),
                )
                .returning(export_jobs.c.id)
            )
            if deleted is None:
                return False
            _remove_files(self.directory, job_id)
            return True

    def cancel(self, user_id: int, job_id: UUID) -> bool:
        with self.engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            now = datetime.now(UTC)
            owned = (export_jobs.c.id == job_id, export_jobs.c.created_by == user_id)
            changed = db.scalar(
                export_jobs.update()
                .where(*owned, export_jobs.c.status.in_(_ACTIVE))
                .values(status="cancelled", finished_at=now, failure="Cancelled by user")
                .returning(export_jobs.c.id)
            )
            if changed is not None:
                _remove_files(self.directory, job_id)
                return True
            return db.scalar(select(export_jobs.c.id).where(*owned)) is not None

    def open_download(self, user_id: int, job_id: UUID) -> BinaryIO | None:
        info = self.info(user_id, job_id)
        if info is None or not info.available:
            return None
        try:
            fd = os.open(
                self.directory / (str(job_id) + ".zip"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            )
        except OSError:
            return None
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return None
        return os.fdopen(fd, "rb")

    def _begin(self, job_id: UUID) -> BinaryIO:
        fd: int | None = None
        try:
            with self.engine.begin() as db:
                db.exec_driver_sql("BEGIN IMMEDIATE")
                claimed = db.scalar(
                    export_jobs.update()
                    .where(
                        export_jobs.c.id == job_id,
                        export_jobs.c.status == "queued",
                        export_jobs.c.expires_at > datetime.now(UTC),
                    )
                    .values(status="running", started_at=datetime.now(UTC))
                    .returning(export_jobs.c.id)
                )
                if claimed is None:
                    raise _StoppedError
                fd = os.open(
                    self.directory / (str(job_id) + ".part"),
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                    0o600,
                )
                os.fchmod(fd, 0o600)
            return os.fdopen(fd, "wb")
        except BaseException:
            if fd is not None:
                os.close(fd)
            raise

    def _progress(
        self,
        job_id: UUID,
        processed: int,
        failed: int,
        output_bytes: int,
        asset_failure: AssetFailure | None,
    ) -> None:
        with self.engine.begin() as db:
            changed = db.scalar(
                export_jobs.update()
                .where(
                    export_jobs.c.id == job_id,
                    export_jobs.c.status == "running",
                    export_jobs.c.expires_at > datetime.now(UTC),
                )
                .values(processed=processed, failed=failed, output_bytes=output_bytes)
                .returning(export_jobs.c.id)
            )
            if changed is None:
                raise _StoppedError
            if asset_failure is not None:
                db.execute(
                    export_asset_failures.insert().values(job_id=job_id, **asdict(asset_failure))
                )

    def _finish(self, job_id: UUID, output_bytes: int) -> None:
        now = datetime.now(UTC)
        name = str(job_id) + ".zip"
        with self.engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            changed = db.scalar(
                export_jobs.update()
                .where(
                    export_jobs.c.id == job_id,
                    export_jobs.c.status == "running",
                    export_jobs.c.expires_at > now,
                )
                .values(
                    status="done",
                    finished_at=now,
                    output_filename=name,
                    output_bytes=output_bytes,
                )
                .returning(export_jobs.c.id)
            )
            if changed is None:
                raise _StoppedError
            (self.directory / (str(job_id) + ".part")).replace(self.directory / name)

    def _fail(self, job_id: UUID, message: str) -> None:
        _remove_files(self.directory, job_id)
        with self.engine.begin() as db:
            db.execute(
                export_jobs.update()
                .where(export_jobs.c.id == job_id, export_jobs.c.status.in_(_ACTIVE))
                .values(status="failed", finished_at=datetime.now(UTC), failure=message)
            )

    async def _run(self, client: ImmichClient, plan: _Plan) -> None:
        try:
            async with self._slots:
                with self._begin(plan.id) as stream:
                    await require_immich_identity(client, self.engine)
                    self._progress(plan.id, 0, 0, 0, None)
                    await self._write(client, plan, stream)
                    output_bytes = stream.tell()
                    if output_bytes > self._limit:
                        raise _ByteLimitError
                self._finish(plan.id, output_bytes)
        except _StoppedError:
            _remove_files(self.directory, plan.id)
        except _ByteLimitError:
            self._fail(plan.id, "The export exceeds the configured ZIP byte limit.")
        except asyncio.CancelledError:
            self._fail(plan.id, "The server stopped before this export finished.")
            raise
        except (ImmichError, ImmichIdentityError):
            self._fail(plan.id, "Could not verify the configured Immich account.")
        except ImageProcessingError:
            self._fail(plan.id, "No selected photos could be exported.")
        except Exception:
            self._fail(plan.id, "Could not complete the export.")

    async def _write(self, client: ImmichClient, plan: _Plan, stream: BinaryIO) -> None:
        written = failed = 0
        with ZipFile(stream, "w", compression=ZIP_STORED) as archive:
            for processed, asset_id in enumerate(plan.assets, start=1):
                asset_failure = None
                try:
                    source = await client.download_original(
                        asset_id, edited=plan.profile.prefer_edited
                    )
                    jpeg = await asyncio.to_thread(
                        process_jpeg,
                        source,
                        plan.profile.image_options(),
                        plan.metadata,
                        max_pixels=self._pixels,
                    )
                except ImmichResponseTooLargeError:
                    asset_failure = AssetFailure(asset_id, "too_large")
                except ImmichError:
                    asset_failure = AssetFailure(asset_id, "download_failed")
                except ImageProcessingError as exc:
                    asset_failure = AssetFailure(asset_id, exc.reason)
                else:
                    # Reserve local/central entry headers, ZIP64 extras and the trailer.
                    if stream.tell() + len(jpeg) + (written + 1) * 256 + 256 > self._limit:
                        raise _ByteLimitError
                    written += 1
                    archive.writestr(f"{written:04d}.jpg", jpeg)
                if asset_failure is not None:
                    failed += 1
                    _logger.warning("Export asset %s failed: %s", asset_id, asset_failure.reason)
                self._progress(plan.id, processed, failed, stream.tell(), asset_failure)
        if written == 0:
            raise ImageProcessingError("No selected photos could be exported.")

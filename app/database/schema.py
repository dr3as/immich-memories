"""SQLAlchemy Core schema for application-owned data."""

from datetime import UTC, datetime
from unicodedata import normalize
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator[datetime]):
    """Store UTC in SQLite and return aware datetimes to callers."""

    impl = sa.DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError("Database timestamps must include a timezone")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class CanonicalUUID(TypeDecorator[UUID]):
    """Use lowercase hyphenated UUIDs in SQLite."""

    impl = sa.String(36)
    cache_ok = True

    def process_bind_param(self, value: UUID | None, dialect: Dialect) -> str | None:
        return None if value is None else str(UUID(str(value)))

    def process_result_value(self, value: str | None, dialect: Dialect) -> UUID | None:
        return None if value is None else UUID(value)


def normalize_username(username: str) -> str:
    """Compute the lookup key when writing or looking up a display username."""

    return normalize("NFKC", username).casefold()


metadata = sa.MetaData()

users = sa.Table(
    "users",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("username", sa.String, nullable=False),
    sa.Column("username_key", sa.String, nullable=False),
    sa.Column("password_hash", sa.String, nullable=False),
    sa.Column("role", sa.String, nullable=False),
    sa.Column("must_change_password", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column(
        "created_at", UTCDateTime(), nullable=False, server_default=sa.func.current_timestamp()
    ),
    sa.Column(
        "updated_at", UTCDateTime(), nullable=False, server_default=sa.func.current_timestamp()
    ),
    sa.UniqueConstraint("username_key", name="uq_users_username_key"),
    sa.CheckConstraint("length(trim(username)) > 0", name="ck_users_name_present"),
    sa.CheckConstraint("role IN ('admin', 'user')", name="ck_users_role"),
    sa.CheckConstraint("must_change_password IN (0, 1)", name="ck_users_must_change_password"),
)

instance = sa.Table(
    "instance",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("immich_user_id", CanonicalUUID(), nullable=False),
    sa.Column("last_seen_version", sa.String),
    sa.CheckConstraint("id = 1", name="ck_instance_singleton"),
)

settings = sa.Table(
    "settings",
    metadata,
    sa.Column(
        "user_id",
        sa.Integer,
        sa.ForeignKey("users.id", name="fk_settings_user", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
    ),
    sa.Column("keep_capture_datetime", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("keep_camera", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("keep_gps", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("prefer_edited", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.CheckConstraint(
        "keep_capture_datetime IN (0, 1) AND keep_camera IN (0, 1) "
        "AND keep_gps IN (0, 1) AND prefer_edited IN (0, 1)",
        name="ck_settings_boolean_flags",
    ),
)

exclusions = sa.Table(
    "exclusions",
    metadata,
    sa.Column(
        "user_id",
        sa.Integer,
        sa.ForeignKey("users.id", name="fk_exclusions_user", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
    ),
    sa.Column("asset_id", CanonicalUUID(), primary_key=True),
    sa.Column(
        "created_at", UTCDateTime(), nullable=False, server_default=sa.func.current_timestamp()
    ),
    sa.Column("reason", sa.String),
)

export_profiles = sa.Table(
    "export_profiles",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column(
        "user_id",
        sa.Integer,
        sa.ForeignKey("users.id", name="fk_export_profiles_user", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("name", sa.String, nullable=False),
    sa.Column("width", sa.Integer),
    sa.Column("height", sa.Integer),
    sa.Column("jpeg_quality", sa.Integer, nullable=False),
    sa.Column("resize_mode", sa.String, nullable=False, server_default="fit"),
    sa.Column("background_color", sa.String),
    sa.Column("max_photos", sa.Integer),
    sa.Column("randomize_order", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("prefer_edited", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.UniqueConstraint("user_id", "name", name="uq_export_profiles_user_name"),
    sa.CheckConstraint("length(trim(name)) > 0", name="ck_export_profiles_name_present"),
    sa.CheckConstraint(
        "(width IS NULL AND height IS NULL) OR "
        "(width IS NOT NULL AND height IS NOT NULL AND width > 0 AND height > 0)",
        name="ck_export_profiles_dimensions",
    ),
    sa.CheckConstraint("jpeg_quality BETWEEN 1 AND 100", name="ck_export_profiles_quality"),
    sa.CheckConstraint(
        "resize_mode IN ('fit', 'fill', 'blur_fill')", name="ck_export_profiles_mode"
    ),
    sa.CheckConstraint(
        "max_photos IS NULL OR max_photos > 0", name="ck_export_profiles_max_photos"
    ),
    sa.CheckConstraint(
        "randomize_order IN (0, 1) AND prefer_edited IN (0, 1)",
        name="ck_export_profiles_boolean_flags",
    ),
)

export_jobs = sa.Table(
    "export_jobs",
    metadata,
    sa.Column("id", CanonicalUUID(), primary_key=True),
    sa.Column(
        "created_by",
        sa.Integer,
        sa.ForeignKey("users.id", name="fk_export_jobs_user"),
        nullable=False,
    ),
    sa.Column("status", sa.String, nullable=False, server_default="queued"),
    sa.Column(
        "created_at", UTCDateTime(), nullable=False, server_default=sa.func.current_timestamp()
    ),
    sa.Column("started_at", UTCDateTime()),
    sa.Column("finished_at", UTCDateTime()),
    sa.Column("expires_at", UTCDateTime()),
    sa.Column(
        "settings_snapshot", sa.JSON, nullable=False, comment="Non-secret export choices only"
    ),
    sa.Column("output_filename", sa.String),
    sa.Column("total", sa.Integer, nullable=False, server_default="0"),
    sa.Column("processed", sa.Integer, nullable=False, server_default="0"),
    sa.Column("failed", sa.Integer, nullable=False, server_default="0"),
    sa.Column("failure", sa.String),
    sa.Column("review_run_id", CanonicalUUID(), comment="Retained after search deletion"),
    sa.Column("output_bytes", sa.Integer),
    sa.CheckConstraint(
        "total >= processed AND processed >= failed AND failed >= 0",
        name="ck_export_jobs_progress",
    ),
    sa.CheckConstraint(
        "status IN ('queued', 'running', 'completed', 'done', 'failed', 'cancelled')",
        name="ck_export_jobs_status",
    ),
    sa.CheckConstraint("json_type(settings_snapshot) = 'object'", name="ck_export_jobs_snapshot"),
    sa.CheckConstraint(
        "output_filename IS NULL OR (length(trim(output_filename)) > 0 "
        "AND output_filename NOT IN ('.', '..') AND instr(output_filename, '/') = 0 "
        "AND instr(output_filename, char(92)) = 0 AND instr(output_filename, ':') = 0 "
        "AND instr(output_filename, char(0)) = 0)",
        name="ck_export_jobs_output_filename",
    ),
    sa.Index("ix_export_jobs_owner_created", "created_by", "created_at"),
    sa.Index("ix_export_jobs_expires_at", "expires_at"),
)

export_asset_failures = sa.Table(
    "export_asset_failures",
    metadata,
    sa.Column(
        "job_id",
        CanonicalUUID(),
        sa.ForeignKey("export_jobs.id", name="fk_export_asset_failures_job", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column("asset_id", CanonicalUUID(), primary_key=True),
    sa.Column("reason", sa.String, nullable=False),
    sa.CheckConstraint(
        "reason IN ('download_failed', 'too_large', 'pixel_limit', 'decode_failed')",
        name="ck_export_asset_failures_reason",
    ),
)

asset_hashes = sa.Table(
    "asset_hashes",
    metadata,
    sa.Column("asset_id", CanonicalUUID(), primary_key=True),
    sa.Column("checksum", sa.String, nullable=False),
    sa.Column("perceptual_hash", sa.String, nullable=False),
    sa.Column(
        "computed_at", UTCDateTime(), nullable=False, server_default=sa.func.current_timestamp()
    ),
    sa.Index("ix_asset_hashes_checksum", "checksum"),
)


sessions = sa.Table(
    "sessions",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("created_at", UTCDateTime(), nullable=False),
    sa.Column("last_seen_at", UTCDateTime(), nullable=False),
    sa.Column("absolute_expires_at", UTCDateTime(), nullable=False),
    sa.Column("password_change_only", sa.Boolean, nullable=False),
    sa.Column("csrf_token", sa.String(43), nullable=False),
    sa.CheckConstraint("password_change_only IN (0, 1)", name="ck_sessions_restricted"),
    sa.Index("ix_sessions_user", "user_id"),
)


MAX_SELECTED_PEOPLE = 25

selected_people = sa.Table(
    "selected_people",
    metadata,
    sa.Column(
        "user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    ),
    sa.Column("person_id", CanonicalUUID(), primary_key=True),
    sa.Column("position", sa.Integer, nullable=False),
    sa.UniqueConstraint("user_id", "position", name="uq_selected_people_position"),
    sa.CheckConstraint(
        "length(person_id) = 36 AND substr(person_id, 9, 1) = '-' "
        "AND substr(person_id, 14, 1) = '-' AND substr(person_id, 19, 1) = '-' "
        "AND substr(person_id, 24, 1) = '-' AND length(replace(person_id, '-', '')) = 32 "
        "AND replace(person_id, '-', '') NOT GLOB '*[^0-9a-f]*'",
        name="ck_selected_people_canonical_uuid",
    ),
    sa.CheckConstraint(
        "typeof(position) = 'integer' AND position BETWEEN 0 AND 24",
        name="ck_selected_people_position",
    ),
)


review_runs = sa.Table(
    "review_runs",
    metadata,
    sa.Column("id", CanonicalUUID(), primary_key=True),
    sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("month", sa.Integer, nullable=False),
    sa.Column("start_year", sa.Integer),
    sa.Column("end_year", sa.Integer),
    sa.Column("exclude_current_year", sa.Boolean, nullable=False),
    sa.Column("person_ids", sa.JSON, nullable=False),
    sa.Column("stop_reason", sa.String, nullable=False),
    sa.Column("created_at", UTCDateTime(), nullable=False),
    sa.Column("random_seed", CanonicalUUID(), nullable=False),
    sa.Column("name", sa.String),
    sa.Column("moment_minutes", sa.Integer),
    sa.CheckConstraint("moment_minutes IN (0, 1, 5, 15)", name="ck_review_runs_moments"),
    sa.CheckConstraint(
        "typeof(month) = 'integer' AND month BETWEEN 1 AND 12", name="ck_review_runs_month"
    ),
    sa.CheckConstraint(
        "(start_year IS NULL OR start_year BETWEEN 1900 AND 9999) AND "
        "(end_year IS NULL OR end_year BETWEEN 1900 AND 9999) AND "
        "(start_year IS NULL OR end_year IS NULL OR start_year <= end_year)",
        name="ck_review_runs_years",
    ),
    sa.CheckConstraint("exclude_current_year IN (0, 1)", name="ck_review_runs_exclude"),
    sa.CheckConstraint(
        "json_type(person_ids) = 'array' AND json_array_length(person_ids) BETWEEN 1 AND 25",
        name="ck_review_runs_people",
    ),
    sa.CheckConstraint(
        "stop_reason IN ('complete', 'result_cap', 'scan_cap', 'page_cap')",
        name="ck_review_runs_stop_reason",
    ),
    sa.Index("ix_review_runs_owner_created", "user_id", "created_at"),
)

review_items = sa.Table(
    "review_items",
    metadata,
    sa.Column(
        "run_id",
        CanonicalUUID(),
        sa.ForeignKey("review_runs.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column("asset_id", CanonicalUUID(), primary_key=True),
    sa.Column("position", sa.Integer, nullable=False),
    sa.Column("local_date_time", sa.DateTime, nullable=False),
    sa.Column("year", sa.Integer, nullable=False),
    sa.Column("people", sa.JSON, nullable=False),
    sa.Column("width", sa.Integer),
    sa.Column("height", sa.Integer),
    sa.Column("selected", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.UniqueConstraint("run_id", "position", name="uq_review_items_position"),
    sa.CheckConstraint(
        "typeof(position) = 'integer' AND position BETWEEN 0 AND 9999",
        name="ck_review_items_position",
    ),
    sa.CheckConstraint("year BETWEEN 1900 AND 9999", name="ck_review_items_year"),
    sa.CheckConstraint("json_type(people) = 'array'", name="ck_review_items_people"),
    sa.CheckConstraint(
        "(width IS NULL OR width >= 0) AND (height IS NULL OR height >= 0)",
        name="ck_review_items_dimensions",
    ),
    sa.CheckConstraint("selected IN (0, 1)", name="ck_review_items_selected"),
    sa.CheckConstraint(
        "length(asset_id) = 36 AND substr(asset_id, 9, 1) = '-' "
        "AND substr(asset_id, 14, 1) = '-' AND substr(asset_id, 19, 1) = '-' "
        "AND substr(asset_id, 24, 1) = '-' AND length(replace(asset_id, '-', '')) = 32 "
        "AND replace(asset_id, '-', '') NOT GLOB '*[^0-9a-f]*'",
        name="ck_review_items_canonical_uuid",
    ),
)

"""Persist bounded, short-lived review runs."""

import sqlalchemy as sa
from alembic import op

revision = "0004_review_runs"
down_revision = "0003_selected_people"


def upgrade() -> None:
    op.create_table(
        "review_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("month", sa.Integer, nullable=False),
        sa.Column("start_year", sa.Integer),
        sa.Column("end_year", sa.Integer),
        sa.Column("exclude_current_year", sa.Boolean, nullable=False),
        sa.Column("person_ids", sa.JSON, nullable=False),
        sa.Column("stop_reason", sa.String, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("random_seed", sa.String(36), nullable=False),
        sa.UniqueConstraint("user_id", name="uq_review_runs_user"),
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
    )

    op.create_table(
        "review_items",
        sa.Column(
            "run_id",
            sa.String(36),
            sa.ForeignKey("review_runs.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("asset_id", sa.String(36), primary_key=True),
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
    op.create_index("ix_review_runs_created_at", "review_runs", ["created_at"])


def downgrade() -> None:
    raise RuntimeError("Database migrations are forward-only")

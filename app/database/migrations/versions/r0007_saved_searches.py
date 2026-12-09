"""Keep multiple review runs per user and record export provenance."""

import sqlalchemy as sa
from alembic import op

revision = "0007_saved_searches"
down_revision = "0006_export_asset_failures"


def upgrade() -> None:
    # Rebuilding review_runs cascades to review_items with foreign keys enabled.
    # Preserve the child rows in a temporary table in the same transaction.
    op.execute(
        "CREATE TEMP TABLE saved_review_items AS SELECT run_id, asset_id, position, "
        "local_date_time, year, people, width, height, selected FROM review_items"
    )
    with op.batch_alter_table("review_runs", recreate="always") as batch:
        batch.drop_constraint("uq_review_runs_user", type_="unique")
        batch.drop_index("ix_review_runs_created_at")
        batch.add_column(sa.Column("name", sa.String))
        batch.add_column(sa.Column("moment_minutes", sa.Integer))
        batch.create_check_constraint("ck_review_runs_moments", "moment_minutes IN (0, 1, 5, 15)")
        batch.create_index("ix_review_runs_owner_created", ["user_id", "created_at"])
    op.execute(
        "INSERT INTO review_items (run_id, asset_id, position, local_date_time, year, people, "
        "width, height, selected) SELECT run_id, asset_id, position, local_date_time, year, "
        "people, width, height, selected FROM saved_review_items"
    )
    op.execute("DROP TABLE saved_review_items")
    op.add_column(
        "export_jobs",
        sa.Column("review_run_id", sa.String(36), comment="Retained after search deletion"),
    )


def downgrade() -> None:
    raise RuntimeError("Database migrations are forward-only")

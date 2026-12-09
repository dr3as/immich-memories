"""Store safe, per-asset reasons for export failures."""

import sqlalchemy as sa
from alembic import op

revision = "0006_export_asset_failures"
down_revision = "0005_export_progress"


def upgrade() -> None:
    op.create_table(
        "export_asset_failures",
        sa.Column("job_id", sa.String(36), primary_key=True),
        sa.Column("asset_id", sa.String(36), primary_key=True),
        sa.Column("reason", sa.String, nullable=False),
        sa.ForeignKeyConstraint(
            ["job_id"], ["export_jobs.id"], name="fk_export_asset_failures_job", ondelete="CASCADE"
        ),
        sa.CheckConstraint(
            "reason IN ('download_failed', 'too_large', 'pixel_limit', 'decode_failed')",
            name="ck_export_asset_failures_reason",
        ),
    )


def downgrade() -> None:
    raise RuntimeError("Database migrations are forward-only")

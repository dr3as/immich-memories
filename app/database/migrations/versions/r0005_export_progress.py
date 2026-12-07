"""Record progress and failures for export jobs."""

import sqlalchemy as sa
from alembic import op

revision = "0005_export_progress"
down_revision = "0004_review_runs"


def upgrade() -> None:
    with op.batch_alter_table("export_jobs") as batch:
        batch.add_column(sa.Column("total", sa.Integer, nullable=False, server_default="0"))
        batch.add_column(sa.Column("processed", sa.Integer, nullable=False, server_default="0"))
        batch.add_column(sa.Column("failed", sa.Integer, nullable=False, server_default="0"))
        batch.add_column(sa.Column("failure", sa.String))
        batch.create_check_constraint(
            "ck_export_jobs_progress", "total >= processed AND processed >= failed AND failed >= 0"
        )
        batch.drop_constraint("ck_export_jobs_status", type_="check")
        batch.create_check_constraint(
            "ck_export_jobs_status",
            "status IN ('queued', 'running', 'completed', 'done', 'failed', 'cancelled')",
        )


def downgrade() -> None:
    raise RuntimeError("Database migrations are forward-only")

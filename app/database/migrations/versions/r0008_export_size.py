"""Record export sizes for progress estimates and history."""

import sqlalchemy as sa
from alembic import op

revision = "0008_export_size"
down_revision = "0007_saved_searches"


def upgrade() -> None:
    op.add_column("export_jobs", sa.Column("output_bytes", sa.Integer))


def downgrade() -> None:
    raise RuntimeError("Database migrations are forward-only")

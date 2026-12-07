"""Store authentication sessions."""

import sqlalchemy as sa
from alembic import op

revision = "0002_sessions"
down_revision = "0001_initial"


def upgrade() -> None:
    op.create_table(
        "sessions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("absolute_expires_at", sa.DateTime(), nullable=False),
        sa.Column("password_change_only", sa.Boolean, nullable=False),
        sa.Column("csrf_token", sa.String(43), nullable=False),
        sa.CheckConstraint("password_change_only IN (0, 1)", name="ck_sessions_restricted"),
    )
    op.create_index("ix_sessions_user", "sessions", ["user_id"])


def downgrade() -> None:
    raise RuntimeError("Database migrations are forward-only")

"""Persist ordered per-user person preferences."""

import sqlalchemy as sa
from alembic import op

revision = "0003_selected_people"
down_revision = "0002_sessions"


def upgrade() -> None:
    op.create_table(
        "selected_people",
        sa.Column(
            "user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("person_id", sa.String(36), primary_key=True),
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


def downgrade() -> None:
    raise RuntimeError("Database migrations are forward-only")

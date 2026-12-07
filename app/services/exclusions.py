"""Maintain permanent exclusions for one application user."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.engine import Engine

from app.database.schema import exclusions, review_items
from app.services.review import _active_run


def excluded_assets(engine: Engine, user_id: int) -> tuple[UUID, ...]:
    with engine.connect() as db:
        return tuple(
            db.scalars(
                select(exclusions.c.asset_id)
                .where(exclusions.c.user_id == user_id)
                .order_by(exclusions.c.created_at.desc(), exclusions.c.asset_id)
            )
        )


def exclude_photo(engine: Engine, user_id: int, run_id: UUID, asset_id: UUID) -> bool:
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        run = _active_run(db, user_id)
        if run is None or run.id != run_id:
            return False
        removed = db.scalar(
            review_items.delete()
            .where(review_items.c.run_id == run_id, review_items.c.asset_id == asset_id)
            .returning(review_items.c.asset_id)
        )
        if removed is None:
            return False
        db.execute(
            insert(exclusions).values(user_id=user_id, asset_id=asset_id).on_conflict_do_nothing()
        )
        return True


def restore_photo(engine: Engine, user_id: int, asset_id: UUID) -> bool:
    with engine.begin() as db:
        return (
            db.scalar(
                exclusions.delete()
                .where(exclusions.c.user_id == user_id, exclusions.c.asset_id == asset_id)
                .returning(exclusions.c.asset_id)
            )
            is not None
        )

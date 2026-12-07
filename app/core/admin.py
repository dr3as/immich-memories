"""Transactional account administration and local recovery."""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.engine import Connection, Engine

from app.core.auth import Auth, Session
from app.database.schema import export_jobs, sessions, settings, users
from app.services.exports import remove_user_exports


class Result(StrEnum):
    OK = "ok"
    FORBIDDEN = "forbidden"
    MISSING = "missing"
    LAST_ADMIN = "last_admin"
    DUPLICATE = "duplicate"
    EXPORTS = "exports"
    CHANGED = "changed"


@dataclass(frozen=True, slots=True)
class UserSummary:
    id: int
    username: str
    role: str
    must_change_password: bool
    created_at: datetime


def _replace_password(db: Connection, user_id: int, password_hash: str) -> None:
    db.execute(
        users.update()
        .where(users.c.id == user_id)
        .values(
            password_hash=password_hash, must_change_password=True, updated_at=datetime.now(UTC)
        )
    )
    db.execute(sessions.delete().where(sessions.c.user_id == user_id))


def recover_admin(engine: Engine, key: str, password_hash: str) -> bool:
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        user_id = db.scalar(
            sa.select(users.c.id).where(users.c.username_key == key, users.c.role == "admin")
        )
        if user_id is None:
            return False
        _replace_password(db, user_id, password_hash)
        return True


def _would_remove_last_admin(db: Connection, role: str) -> bool:
    if role != "admin":
        return False
    return (
        db.scalar(sa.select(sa.func.count()).select_from(users).where(users.c.role == "admin")) == 1
    )


class UserManagement:
    def __init__(self, auth: Auth, export_directory: Path | None = None) -> None:
        self.auth = auth
        self.export_directory = export_directory
        self.engine = auth.engine

    def authorized(self, actor: Session) -> bool:
        with self.engine.connect() as db:
            return self.auth.is_admin(db, actor)

    def list_users(self) -> tuple[UserSummary, ...]:
        with self.engine.connect() as db:
            rows = db.execute(
                sa.select(
                    users.c.id,
                    users.c.username,
                    users.c.role,
                    users.c.must_change_password,
                    users.c.created_at,
                ).order_by(users.c.username_key)
            )
            return tuple(UserSummary(*row) for row in rows)

    def lookup(self, user_id: int) -> tuple[str, str] | None:
        with self.engine.connect() as db:
            row = db.execute(
                sa.select(users.c.username, users.c.password_hash).where(users.c.id == user_id)
            ).first()
            return (row.username, row.password_hash) if row is not None else None

    def create(self, actor: Session, name: str, key: str, role: str, password_hash: str) -> Result:
        with self.engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            if not self.auth.is_admin(db, actor):
                return Result.FORBIDDEN
            query = (
                insert(users)
                .values(
                    username=name,
                    username_key=key,
                    role=role,
                    password_hash=password_hash,
                    must_change_password=True,
                )
                .on_conflict_do_nothing(index_elements=[users.c.username_key])
                .returning(users.c.id)
            )
            user_id = db.execute(query).scalar_one_or_none()
            if user_id is None:
                return Result.DUPLICATE
            db.execute(settings.insert().values(user_id=user_id))
            return Result.OK

    def change_role(self, actor: Session, user_id: int, role: str) -> Result:
        with self.engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            if not self.auth.is_admin(db, actor):
                return Result.FORBIDDEN
            prior = db.scalar(sa.select(users.c.role).where(users.c.id == user_id))
            if prior is None:
                return Result.MISSING
            if role != "admin" and _would_remove_last_admin(db, prior):
                return Result.LAST_ADMIN
            db.execute(
                users.update()
                .where(users.c.id == user_id)
                .values(role=role, updated_at=datetime.now(UTC))
            )
            return Result.OK

    def reset(
        self, actor: Session, user_id: int, expected: tuple[str, str], password_hash: str
    ) -> Result:
        with self.engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            if not self.auth.is_admin(db, actor):
                return Result.FORBIDDEN
            row = db.execute(
                sa.select(users.c.username, users.c.password_hash).where(users.c.id == user_id)
            ).first()
            if row is None:
                return Result.MISSING
            if (row.username, row.password_hash) != expected:
                return Result.CHANGED
            _replace_password(db, user_id, password_hash)
            return Result.OK

    def delete(self, actor: Session, user_id: int) -> Result:
        with self.engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            if not self.auth.is_admin(db, actor):
                return Result.FORBIDDEN
            role = db.scalar(sa.select(users.c.role).where(users.c.id == user_id))
            if role is None:
                return Result.MISSING
            if _would_remove_last_admin(db, role):
                return Result.LAST_ADMIN
            if self.export_directory is not None:
                try:
                    remove_user_exports(db, self.export_directory, user_id)
                except OSError:
                    return Result.EXPORTS
            elif (
                db.scalar(
                    sa.select(export_jobs.c.id).where(export_jobs.c.created_by == user_id).limit(1)
                )
                is not None
            ):
                return Result.EXPORTS
            db.execute(users.delete().where(users.c.id == user_id))
            return Result.OK

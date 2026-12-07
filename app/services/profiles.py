"""Read and write export settings scoped to the signed-in user."""

from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.engine import Connection, Engine

from app.database.schema import export_profiles, settings
from app.services.imaging import ImageOptions, MetadataChoices, ResizeMode

Dimension = Annotated[int, Field(ge=1, le=10_000)]


class Profile(BaseModel):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, hide_input_in_errors=True)

    name: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    width: Dimension | None = None
    height: Dimension | None = None
    jpeg_quality: Annotated[int, Field(ge=1, le=100)] = 90
    resize_mode: ResizeMode = "fit"
    background_color: Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")] = "#000000"
    max_photos: Annotated[int, Field(ge=1, le=10_000)] | None = None
    randomize_order: bool = False
    prefer_edited: bool = True

    @model_validator(mode="after")
    def dimensions(self) -> Self:
        if (self.width is None) != (self.height is None):
            raise ValueError("Enter both dimensions or choose original resolution.")
        return self

    def image_options(self) -> ImageOptions:
        return ImageOptions(
            self.width, self.height, self.jpeg_quality, self.resize_mode, self.background_color
        )


DEFAULT_PROFILE = Profile(name="1920\u00d71080 Fit", width=1920, height=1080)


def _profile(values: dict[str, object]) -> Profile:
    if values["background_color"] is None:
        values["background_color"] = "#000000"
    return Profile.model_validate(values)


def list_profiles(engine: Engine, user_id: int) -> tuple[tuple[int, Profile], ...]:
    with engine.connect() as db:
        return tuple(
            (row.id, _profile(dict(row)))
            for row in db.execute(
                select(export_profiles)
                .where(export_profiles.c.user_id == user_id)
                .order_by(export_profiles.c.name)
            ).mappings()
        )


def owned_profile(db: Connection, user_id: int, profile_id: int) -> Profile | None:
    row = (
        db.execute(
            select(export_profiles).where(
                export_profiles.c.user_id == user_id,
                export_profiles.c.id == profile_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    return _profile(dict(row)) if row is not None else None


def save_profile(engine: Engine, user_id: int, profile_id: int | None, profile: Profile) -> bool:
    with engine.begin() as db:
        values = profile.model_dump()
        if profile_id is None:
            db.execute(export_profiles.insert().values(user_id=user_id, **values))
            return True
        return (
            db.scalar(
                export_profiles.update()
                .where(export_profiles.c.user_id == user_id, export_profiles.c.id == profile_id)
                .values(values)
                .returning(export_profiles.c.id)
            )
            is not None
        )


def delete_profile(engine: Engine, user_id: int, profile_id: int) -> bool:
    with engine.begin() as db:
        return (
            db.scalar(
                export_profiles.delete()
                .where(export_profiles.c.user_id == user_id, export_profiles.c.id == profile_id)
                .returning(export_profiles.c.id)
            )
            is not None
        )


def metadata_choices(db: Connection, user_id: int) -> MetadataChoices:
    row = db.execute(
        select(settings.c.keep_capture_datetime, settings.c.keep_camera, settings.c.keep_gps).where(
            settings.c.user_id == user_id
        )
    ).one_or_none()
    return MetadataChoices(*row) if row is not None else MetadataChoices()


def load_metadata(engine: Engine, user_id: int) -> MetadataChoices:
    with engine.connect() as db:
        return metadata_choices(db, user_id)


def save_metadata(engine: Engine, user_id: int, choices: MetadataChoices) -> None:
    fields = {
        "keep_capture_datetime": choices.keep_capture_datetime,
        "keep_camera": choices.keep_camera,
        "keep_gps": choices.keep_gps,
    }
    with engine.begin() as db:
        db.execute(
            insert(settings)
            .values(user_id=user_id, **fields)
            .on_conflict_do_update(index_elements=[settings.c.user_id], set_=fields)
        )

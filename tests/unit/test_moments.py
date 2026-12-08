from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.services.discovery import DiscoveryItem, moment_keepers


def test_moment_keeper_priorities_and_boundaries() -> None:
    def item(number: int, minutes: int) -> DiscoveryItem:
        date = datetime(2024, 1, 1, tzinfo=UTC) + timedelta(minutes=minutes)
        return DiscoveryItem(
            UUID(int=number, version=4),
            UUID(int=99, version=4),
            date,
            date.year,
            (),
            "synthetic-checksum",
            None,
            False,
            50,
            50,
            None,
        )

    photos = [
        replace(item(1, 0), is_edited=True, width=100),
        replace(item(2, 5), is_favorite=True),
        replace(item(3, 30), width=500),
        replace(item(4, 31), is_edited=True),
        item(5, 60),
        replace(item(6, 61), width=100),
        replace(item(7, 66), width=100),
        item(8, 72),
    ]
    assert moment_keepers(list(reversed(photos)), 5) == {photos[i].id for i in (1, 3, 5, 6, 7)}
    assert moment_keepers(photos, 0) == {photo.id for photo in photos}


def test_moment_window_is_fixed_from_first_photo() -> None:
    def item(number: int, minutes: int) -> DiscoveryItem:
        date = datetime(2024, 1, 1, 18, tzinfo=UTC) + timedelta(minutes=minutes)
        return DiscoveryItem(
            UUID(int=number, version=4),
            UUID(int=99, version=4),
            date,
            date.year,
            (),
            "synthetic-checksum",
            None,
            False,
            50,
            50,
            None,
        )

    # A steady capture every four minutes must not collapse into one moment.
    photos = [item(number, number * 4) for number in range(6)]
    assert moment_keepers(photos, 5) == {photos[i].id for i in (0, 2, 4)}

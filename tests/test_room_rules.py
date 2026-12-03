"""Pure rules for the current room status (no database)."""

from datetime import UTC, datetime, timedelta

import pytest

from app.models import SensorReading
from app.schemas.rooms import ReadingStatus
from app.service.rooms.service import room_status, sensor_status
from app.service.rules import Rules

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
RULES = Rules(min_value=2.0, max_value=8.0, stale_after=timedelta(minutes=10))
FRESH = NOW - timedelta(minutes=1)


def _reading(temperature: float, received_at: datetime) -> SensorReading:
    return SensorReading(temperature=temperature, received_at=received_at)


@pytest.mark.parametrize(
    ("temperature", "expected"),
    [
        (1.9, ReadingStatus.OUT_OF_RANGE),
        (2.0, ReadingStatus.OK),  # exactly 2.0 is safe
        (5.0, ReadingStatus.OK),
        (8.0, ReadingStatus.OK),  # exactly 8.0 is safe
        (8.1, ReadingStatus.OUT_OF_RANGE),
    ],
)
def test_range_boundaries(temperature: float, expected: ReadingStatus) -> None:
    assert sensor_status(_reading(temperature, FRESH), NOW, RULES) == expected


def test_reading_older_than_n_minutes_is_no_recent_data() -> None:
    old = NOW - timedelta(minutes=11)
    assert sensor_status(_reading(5.0, old), NOW, RULES) == ReadingStatus.NO_RECENT_DATA


def test_reading_exactly_n_minutes_old_still_counts() -> None:
    edge = NOW - timedelta(minutes=10)
    assert sensor_status(_reading(5.0, edge), NOW, RULES) == ReadingStatus.OK


def test_stale_wins_over_out_of_range() -> None:
    # An old warm value says nothing about the room now; it's "no recent data".
    old = NOW - timedelta(minutes=30)
    assert sensor_status(_reading(9.0, old), NOW, RULES) == ReadingStatus.NO_RECENT_DATA


def test_sensor_that_never_reported_is_no_recent_data() -> None:
    assert sensor_status(None, NOW, RULES) == ReadingStatus.NO_RECENT_DATA


def test_room_without_sensors_is_no_recent_data_not_ok() -> None:
    assert room_status([]) == ReadingStatus.NO_RECENT_DATA


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ([ReadingStatus.OK, ReadingStatus.OK], ReadingStatus.OK),
        (
            [ReadingStatus.OK, ReadingStatus.NO_RECENT_DATA],
            ReadingStatus.NO_RECENT_DATA,
        ),
        (
            [
                ReadingStatus.NO_RECENT_DATA,
                ReadingStatus.OUT_OF_RANGE,
                ReadingStatus.OK,
            ],
            ReadingStatus.OUT_OF_RANGE,
        ),
    ],
)
def test_room_takes_its_worst_sensor(
    statuses: list[ReadingStatus], expected: ReadingStatus
) -> None:
    assert room_status(statuses) == expected

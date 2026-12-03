"""Monitoring rules shared by room status and alerts. Pure: no database."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.config.settings import settings
from app.models.model import Room


@dataclass(frozen=True)
class Rules:
    """Thresholds for one room."""

    min_c: float
    max_c: float
    stale_after: timedelta
    # An out-of-range alert closes only once the temperature is this far back
    # inside the range, so 8.1, 7.9, 8.1 °C is one alert, not three.
    resolve_margin_c: float = 0.0

    @classmethod
    def for_room(cls, room: Room) -> "Rules":
        return cls(
            min_c=room.min_c,
            max_c=room.max_c,
            stale_after=timedelta(minutes=settings.STALE_AFTER_MINUTES),
            resolve_margin_c=settings.RESOLVE_MARGIN_C,
        )


def is_stale(last_seen: datetime, now: datetime, rules: Rules) -> bool:
    # Uses received_at (server clock), because a sensor clock can be wrong.
    return now - last_seen > rules.stale_after


def is_out_of_range(temperature: float, rules: Rules) -> bool:
    # Exactly min_c and exactly max_c are safe.
    return temperature < rules.min_c or temperature > rules.max_c


def is_back_in_range(temperature: float, rules: Rules) -> bool:
    """Safe enough to close an open out-of-range alert.

    The margin never takes more than a quarter of the range from each side,
    so a narrow range still has values that close the alert.
    """
    margin = min(rules.resolve_margin_c, (rules.max_c - rules.min_c) / 4)
    return rules.min_c + margin <= temperature <= rules.max_c - margin

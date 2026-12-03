"""Monitoring rules shared by room status, alerts and reports. Pure: no database."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.config.settings import settings
from app.models.model import Room, RoomLimit

TEMPERATURE = "temperature"
_UNITS = {TEMPERATURE: "°C", "humidity": "%RH"}


def unit_for(type_of_sensor: str) -> str:
    return _UNITS.get(type_of_sensor, "")


@dataclass(frozen=True)
class Rules:
    """Thresholds for one sensor: its room's limits for the sensor's type.

    A None limit is open: a door sensor (0 closed, 1 open) has only max 0.
    A sensor type with no limits at all is only watched for silence.
    """

    min_value: float | None
    max_value: float | None
    stale_after: timedelta
    # An out-of-range alert closes only once the value is this far back
    # inside the range, so 8.1, 7.9, 8.1 °C is one alert, not three.
    resolve_margin: float = 0.0

    @classmethod
    def for_sensor(
        cls,
        room: Room,
        type_of_sensor: str,
        limits: Mapping[str, RoomLimit] | None = None,
    ) -> "Rules":
        if type_of_sensor == TEMPERATURE:
            low: float | None = room.min_c
            high: float | None = room.max_c
        elif limits and type_of_sensor in limits:
            low = limits[type_of_sensor].min_value
            high = limits[type_of_sensor].max_value
        else:
            low = high = None
        return cls(
            min_value=low,
            max_value=high,
            stale_after=timedelta(minutes=settings.STALE_AFTER_MINUTES),
            resolve_margin=settings.RESOLVE_MARGIN_C,
        )

    @property
    def has_range(self) -> bool:
        return self.min_value is not None or self.max_value is not None

    def describe(self, unit: str) -> str:
        if self.min_value is not None and self.max_value is not None:
            return f"{self.min_value}–{self.max_value} {unit}".strip()
        if self.max_value is not None:
            return f"at most {self.max_value} {unit}".strip()
        if self.min_value is not None:
            return f"at least {self.min_value} {unit}".strip()
        return "no limits"


def is_stale(last_seen: datetime, now: datetime, rules: Rules) -> bool:
    # Uses received_at (server clock), because a sensor clock can be wrong.
    return now - last_seen > rules.stale_after


def excess(value: float, rules: Rules) -> float:
    """How far outside the range the value is (0 inside). The limits
    themselves are safe."""
    if rules.min_value is not None and value < rules.min_value:
        return rules.min_value - value
    if rules.max_value is not None and value > rules.max_value:
        return value - rules.max_value
    return 0.0


def is_out_of_range(value: float, rules: Rules) -> bool:
    return excess(value, rules) > 0


def is_back_in_range(value: float, rules: Rules) -> bool:
    """Safe enough to close an open out-of-range alert.

    With both limits, the margin never takes more than a quarter of the range
    from each side, so a narrow range still has values that close the alert.
    """
    margin = rules.resolve_margin
    if rules.min_value is not None and rules.max_value is not None:
        margin = min(margin, (rules.max_value - rules.min_value) / 4)
    if rules.min_value is not None and value < rules.min_value + margin:
        return False
    if rules.max_value is not None and value > rules.max_value - margin:
        return False
    return True


# --- Excursions ----------------------------------------------------------------


@dataclass(frozen=True)
class Excursion:
    worst_value: float | None  # the value furthest outside the range
    degree_minutes: float  # sum of (how far outside) x (minutes it lasted)


def excursion(
    readings: Iterable[tuple[datetime, float]], end: datetime, rules: Rules
) -> Excursion:
    """Summarise readings (oldest first) up to `end`. Each value holds until
    the next reading: sensors report a value, not a curve."""
    points = list(readings)
    worst: float | None = None
    worst_excess = 0.0
    total = 0.0
    for i, (at, value) in enumerate(points):
        over = excess(value, rules)
        if over > worst_excess:
            worst, worst_excess = value, over
        until = points[i + 1][0] if i + 1 < len(points) else end
        total += over * max((until - at).total_seconds(), 0) / 60
    return Excursion(worst_value=worst, degree_minutes=round(total, 2))


# --- Contacts on duty ------------------------------------------------------------


def site_zone() -> ZoneInfo:
    return ZoneInfo(settings.SITE_TIMEZONE)


def is_on_duty(
    days: Iterable[int],
    on_duty_from: time | None,
    on_duty_to: time | None,
    now: datetime,
    zone: ZoneInfo,
) -> bool:
    """On duty at `now` (site time)? Hours that end before they start cross
    midnight: 22:00–06:00 on Monday covers Monday night into Tuesday."""
    local = now.astimezone(zone)
    days = set(days)
    if on_duty_from is None or on_duty_to is None:
        return local.weekday() in days
    clock = local.time()
    if on_duty_from <= on_duty_to:
        return local.weekday() in days and on_duty_from <= clock < on_duty_to
    # Overnight: the evening part belongs to today, the morning part to the
    # shift that started yesterday.
    if clock >= on_duty_from:
        return local.weekday() in days
    if clock < on_duty_to:
        return (local.weekday() - 1) % 7 in days
    return False


# --- Quiet windows -----------------------------------------------------------------


def window_is_active(
    start_at: datetime, end_at: datetime, repeat_daily: bool, now: datetime
) -> bool:
    if now < start_at:
        return False
    if not repeat_daily:
        return now < end_at
    length = end_at - start_at
    return (now - start_at) % timedelta(days=1) < length

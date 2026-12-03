"""Pure rules: alerts, escalation, on-duty hours, quiet windows, excursions,
and batch history (no database)."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.models import Alert, AlertKind, NotificationPurpose, RoomContact
from app.service.alerts.escalation import Policy, Recipient, next_action, pick_next
from app.service.alerts.service import wanted_alerts
from app.service.history.service import clip_to_batch
from app.service.rules import (
    Rules,
    excursion,
    is_back_in_range,
    is_on_duty,
    is_out_of_range,
    window_is_active,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)  # a Tuesday
UTC_ZONE = ZoneInfo("UTC")
RULES = Rules(
    min_value=2.0, max_value=8.0, stale_after=timedelta(minutes=10), resolve_margin=0.5
)
POLICY = Policy(
    notify_after=timedelta(minutes=5),
    escalate_after=timedelta(minutes=15),
    remind_every=timedelta(hours=4),
)


def ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


# --- Which alerts a sensor should have ------------------------------------------------


@pytest.mark.parametrize(
    ("value", "last_seen_minutes_ago", "expected"),
    [
        (5.0, 1, set()),
        (8.0, 1, set()),  # the edge is safe
        (8.1, 1, {AlertKind.OUT_OF_RANGE}),
        (1.9, 1, {AlertKind.OUT_OF_RANGE}),
        (5.0, 10, set()),  # exactly N minutes still counts
        (5.0, 11, {AlertKind.SENSOR_SILENT}),
        # Silent after a bad reading: both, the last thing it said was bad.
        (9.0, 30, {AlertKind.SENSOR_SILENT, AlertKind.OUT_OF_RANGE}),
        (None, 30, {AlertKind.SENSOR_SILENT}),  # registered, never reported
        (None, 1, set()),  # just registered: grace period
    ],
)
def test_wanted_alerts(
    value: float | None, last_seen_minutes_ago: float, expected: set[AlertKind]
) -> None:
    assert wanted_alerts(value, ago(last_seen_minutes_ago), NOW, RULES) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (8.1, {AlertKind.OUT_OF_RANGE}),
        (7.9, {AlertKind.OUT_OF_RANGE}),  # in range, but not clearly: stays open
        (7.5, set()),  # max minus margin: closes
        (2.4, {AlertKind.OUT_OF_RANGE}),
        (2.5, set()),
    ],
)
def test_open_range_alert_closes_only_clearly_inside(
    value: float, expected: set[AlertKind]
) -> None:
    wanted = wanted_alerts(value, ago(1), NOW, RULES, range_alert_open=True)
    assert wanted == expected


def test_margin_never_swallows_a_narrow_range() -> None:
    narrow = Rules(
        min_value=4.0,
        max_value=5.0,
        stale_after=timedelta(minutes=10),
        resolve_margin=0.5,
    )
    # Margin is capped at a quarter of the 1 °C range: 4.25..4.75 closes.
    assert is_back_in_range(4.5, narrow)
    assert is_back_in_range(4.25, narrow)
    assert not is_back_in_range(4.2, narrow)


def test_one_sided_limits_for_a_door_sensor() -> None:
    door = Rules(min_value=None, max_value=0, stale_after=timedelta(minutes=10))
    assert not is_out_of_range(0, door)  # closed
    assert is_out_of_range(1, door)  # open
    assert door.describe("") == "at most 0"


def test_type_without_limits_never_goes_out_of_range() -> None:
    none = Rules(min_value=None, max_value=None, stale_after=timedelta(minutes=10))
    assert wanted_alerts(1000.0, ago(1), NOW, none) == set()


# --- Excursion summary ----------------------------------------------------------------


def test_excursion_degree_minutes_hold_each_value_until_the_next() -> None:
    readings = [(ago(30), 9.0), (ago(20), 10.0), (ago(10), 5.0)]
    summary = excursion(readings, NOW, RULES)
    # 1 °C over for 10 min + 2 °C over for 10 min + 0 for the last 10.
    assert summary.degree_minutes == 30.0
    assert summary.worst_value == 10.0


def test_excursion_below_the_range() -> None:
    summary = excursion([(ago(4), 1.0), (ago(2), -1.0)], NOW, RULES)
    assert summary.worst_value == -1.0
    assert summary.degree_minutes == 1.0 * 2 + 3.0 * 2


# --- On duty --------------------------------------------------------------------------


def test_day_shift() -> None:
    days = [0, 1, 2, 3, 4]  # weekdays
    assert is_on_duty(days, time(8), time(17), NOW, UTC_ZONE)  # Tue 12:00
    assert not is_on_duty(days, time(13), time(17), NOW, UTC_ZONE)
    saturday = datetime(2026, 12, 5, 12, tzinfo=UTC)
    assert not is_on_duty(days, time(8), time(17), saturday, UTC_ZONE)


def test_night_shift_crosses_midnight() -> None:
    monday_night = [0]
    tue_3am = datetime(2026, 12, 1, 3, tzinfo=UTC)
    mon_23 = datetime(2026, 11, 30, 23, tzinfo=UTC)
    assert is_on_duty(monday_night, time(22), time(6), mon_23, UTC_ZONE)
    assert is_on_duty(monday_night, time(22), time(6), tue_3am, UTC_ZONE)
    assert not is_on_duty(monday_night, time(22), time(6), NOW, UTC_ZONE)


def test_on_duty_uses_the_site_time_zone() -> None:
    kigali = ZoneInfo("Africa/Kigali")  # UTC+2
    # 07:00 UTC is 09:00 in Kigali.
    assert is_on_duty(
        [1], time(8), time(17), datetime(2026, 12, 1, 7, tzinfo=UTC), kigali
    )
    assert not is_on_duty(
        [1], time(8), time(17), datetime(2026, 12, 1, 7, tzinfo=UTC), UTC_ZONE
    )


# --- Quiet windows --------------------------------------------------------------------


def test_one_off_window() -> None:
    assert window_is_active(ago(10), ago(-10), False, NOW)
    assert not window_is_active(ago(30), ago(10), False, NOW)


def test_daily_window_repeats() -> None:
    # Defrost 02:00-02:30, starting days ago.
    start = datetime(2026, 11, 20, 2, tzinfo=UTC)
    end = start + timedelta(minutes=30)
    assert window_is_active(start, end, True, datetime(2026, 12, 1, 2, 15, tzinfo=UTC))
    assert not window_is_active(
        start, end, True, datetime(2026, 12, 1, 2, 45, tzinfo=UTC)
    )
    assert not window_is_active(
        start, end, True, datetime(2026, 11, 19, 2, 15, tzinfo=UTC)
    )


# --- Who to tell, and when ------------------------------------------------------------


def _contact(cid: int, address: str, **duty: object) -> RoomContact:
    contact = RoomContact(
        id=cid, room_number=1, position=cid, name=address, address=address
    )
    contact.days = list(range(7))
    contact.on_duty_from = None
    contact.on_duty_to = None
    for name, value in duty.items():
        setattr(contact, name, value)
    return contact


A, B, C = _contact(1, "a@x.com"), _contact(2, "b@x.com"), _contact(3, "c@x.com")
CONTACTS = [A, B, C]


def _alert(**fields: object) -> Alert:
    alert = Alert(sensor_id="S-1", room_number=1, kind=AlertKind.OUT_OF_RANGE)
    alert.opened_at = ago(30)
    for name in (
        "first_notified_at",
        "last_escalated_at",
        "last_reminder_at",
        "resolution_notified_at",
        "acknowledged_at",
        "resolved_at",
    ):
        setattr(alert, name, None)
    for name, value in fields.items():
        setattr(alert, name, value)
    return alert


def _next(alert: Alert, told: list[Recipient], muted: bool = False):  # type: ignore[no-untyped-def]
    return next_action(alert, CONTACTS, told, NOW, POLICY, UTC_ZONE, muted)


def told(*contacts: RoomContact) -> list[Recipient]:
    return [Recipient(c.id, c.address) for c in contacts]


def test_first_message_waits_for_the_alert_delay() -> None:
    assert _next(_alert(opened_at=ago(4)), []) is None
    action = _next(_alert(opened_at=ago(5)), [])
    assert action is not None
    assert action.purpose == NotificationPurpose.ALERT
    assert [r.address for r in action.recipients] == ["a@x.com"]


def test_escalates_down_the_list_until_acknowledged() -> None:
    alert = _alert(first_notified_at=ago(20), last_escalated_at=ago(15))
    action = _next(alert, told(A))
    assert action is not None and action.purpose == NotificationPurpose.ESCALATION
    assert [r.address for r in action.recipients] == ["b@x.com"]

    alert.last_escalated_at = ago(15)
    action = _next(alert, told(A, B))
    assert action is not None and [r.address for r in action.recipients] == ["c@x.com"]

    alert.last_escalated_at = ago(14)
    assert _next(alert, told(A, B)) is None  # not yet

    alert.acknowledged_at = ago(1)
    alert.last_escalated_at = ago(60)
    assert _next(alert, told(A, B)) is None


def test_contact_on_duty_is_preferred() -> None:
    off_now = _contact(1, "day@x.com", on_duty_from=time(0), on_duty_to=time(6))
    on_now = _contact(2, "late@x.com", on_duty_from=time(10), on_duty_to=time(18))
    assert pick_next([off_now, on_now], set(), NOW, UTC_ZONE) is on_now
    # Nobody on duty: still tell someone (the first).
    assert pick_next([off_now], set(), NOW, UTC_ZONE) is off_now


def test_reminders_go_to_everyone_told() -> None:
    alert = _alert(
        first_notified_at=ago(250), last_escalated_at=ago(230), acknowledged_at=ago(229)
    )
    action = _next(alert, told(A, B))
    assert action is not None and action.purpose == NotificationPurpose.REMINDER
    assert [r.address for r in action.recipients] == ["a@x.com", "b@x.com"]
    alert.last_reminder_at = ago(1)
    assert _next(alert, told(A, B)) is None


def test_muted_alert_waits() -> None:
    assert _next(_alert(), [], muted=True) is None


def test_resolved_alert_tells_everyone_once_even_when_muted() -> None:
    alert = _alert(resolved_at=ago(1), first_notified_at=ago(20))
    action = _next(alert, told(A, B), muted=True)
    assert action is not None and action.purpose == NotificationPurpose.RESOLVED
    assert len(action.recipients) == 2
    alert.resolution_notified_at = ago(0)
    assert _next(alert, told(A, B)) is None


def test_alert_resolved_before_anyone_was_told_stays_quiet() -> None:
    assert _next(_alert(resolved_at=ago(1)), []) is None


# --- A client sees only their batch's time in the room --------------------------------

DAY1 = datetime(2026, 12, 1, tzinfo=UTC)
DAY5 = datetime(2026, 12, 5, tzinfo=UTC)


def test_period_is_clipped_to_the_batch_span() -> None:
    asked = (DAY1 - timedelta(days=30), DAY5 + timedelta(days=30))
    assert clip_to_batch(DAY1, DAY5, *asked) == (DAY1, DAY5)


def test_no_period_means_the_whole_stay() -> None:
    assert clip_to_batch(DAY1, DAY5, None, None) == (DAY1, DAY5)
    assert clip_to_batch(DAY1, None, None, None) == (DAY1, None)


def test_period_outside_the_span_is_empty() -> None:
    before = (DAY1 - timedelta(days=3), DAY1 - timedelta(days=2))
    start, end = clip_to_batch(DAY1, DAY5, *before)
    assert end is not None and end <= start

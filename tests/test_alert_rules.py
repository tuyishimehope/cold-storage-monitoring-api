"""Pure rules for alerts, escalation and batch history (no database)."""

from datetime import UTC, datetime, timedelta

import pytest

from app.models import Alert, AlertKind, ContactRole
from app.service.alerts.service import due_contact, wanted_alerts
from app.service.history.service import clip_to_batch
from app.service.rules import Rules, is_back_in_range

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
RULES = Rules(
    min_c=2.0, max_c=8.0, stale_after=timedelta(minutes=10), resolve_margin_c=0.5
)
ESCALATE = timedelta(minutes=15)


def ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


# --- Which alerts a sensor should have -----------------------------------------


@pytest.mark.parametrize(
    ("temperature", "last_seen_minutes_ago", "expected"),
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
    temperature: float | None,
    last_seen_minutes_ago: float,
    expected: set[AlertKind],
) -> None:
    assert (
        wanted_alerts(temperature, ago(last_seen_minutes_ago), NOW, RULES) == expected
    )


@pytest.mark.parametrize(
    ("temperature", "expected"),
    [
        (8.1, {AlertKind.OUT_OF_RANGE}),
        (7.9, {AlertKind.OUT_OF_RANGE}),  # in range, but not clearly: stays open
        (7.5, set()),  # max minus margin: closes
        (2.4, {AlertKind.OUT_OF_RANGE}),
        (2.5, set()),
    ],
)
def test_open_range_alert_closes_only_clearly_inside(
    temperature: float, expected: set[AlertKind]
) -> None:
    wanted = wanted_alerts(temperature, ago(1), NOW, RULES, range_alert_open=True)
    assert wanted == expected


def test_margin_never_swallows_a_narrow_range() -> None:
    narrow = Rules(
        min_c=4.0, max_c=5.0, stale_after=timedelta(minutes=10), resolve_margin_c=0.5
    )
    # Margin is capped at a quarter of the 1 °C range: 4.25..4.75 closes.
    assert is_back_in_range(4.5, narrow)
    assert is_back_in_range(4.25, narrow)
    assert not is_back_in_range(4.2, narrow)


# --- Who to tell -----------------------------------------------------------------


def _alert(**fields: object) -> Alert:
    alert = Alert(sensor_id="S-1", room_number=1, kind=AlertKind.OUT_OF_RANGE)
    alert.opened_at = ago(30)
    alert.primary_notified_at = None
    alert.backup_notified_at = None
    alert.acknowledged_at = None
    alert.resolved_at = None
    for name, value in fields.items():
        setattr(alert, name, value)
    return alert


def test_new_alert_goes_to_primary() -> None:
    assert due_contact(_alert(), NOW, ESCALATE) == ContactRole.PRIMARY


def test_nothing_due_before_escalation_time() -> None:
    alert = _alert(primary_notified_at=ago(14))
    assert due_contact(alert, NOW, ESCALATE) is None


def test_unacknowledged_alert_escalates_to_backup() -> None:
    alert = _alert(primary_notified_at=ago(15))
    assert due_contact(alert, NOW, ESCALATE) == ContactRole.BACKUP


def test_acknowledged_alert_does_not_escalate() -> None:
    alert = _alert(primary_notified_at=ago(20), acknowledged_at=ago(18))
    assert due_contact(alert, NOW, ESCALATE) is None


def test_backup_is_told_only_once() -> None:
    alert = _alert(primary_notified_at=ago(40), backup_notified_at=ago(20))
    assert due_contact(alert, NOW, ESCALATE) is None


def test_resolved_alert_tells_nobody() -> None:
    assert due_contact(_alert(resolved_at=ago(1)), NOW, ESCALATE) is None


# --- A client sees only their batch's time in the room --------------------------

DAY1 = datetime(2026, 12, 1, tzinfo=UTC)
DAY5 = datetime(2026, 12, 5, tzinfo=UTC)


def test_period_is_clipped_to_the_batch_span() -> None:
    asked = (DAY1 - timedelta(days=30), DAY5 + timedelta(days=30))
    assert clip_to_batch(DAY1, DAY5, *asked) == (DAY1, DAY5)


def test_period_inside_the_span_is_kept() -> None:
    start, end = DAY1 + timedelta(hours=1), DAY1 + timedelta(hours=2)
    assert clip_to_batch(DAY1, DAY5, start, end) == (start, end)


def test_no_period_means_the_whole_stay() -> None:
    assert clip_to_batch(DAY1, DAY5, None, None) == (DAY1, DAY5)


def test_batch_still_in_room_has_no_end() -> None:
    assert clip_to_batch(DAY1, None, None, None) == (DAY1, None)


def test_period_outside_the_span_is_empty() -> None:
    before = (DAY1 - timedelta(days=3), DAY1 - timedelta(days=2))
    start, end = clip_to_batch(DAY1, DAY5, *before)
    assert end is not None and end <= start

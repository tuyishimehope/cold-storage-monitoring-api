"""Who to tell about an alert, and when. Pure: no database.

For an open alert, in order:
  1. Nothing while a quiet window covers it.
  2. First message, once the problem has lasted `notify_after` (the room's
     alert delay for out-of-range, none for silence), to the first contact on
     duty (or the first contact, if nobody is on duty: never stay silent).
  3. If nobody acknowledges within `escalate_after` of the last message, the
     next contact in the list (again preferring those on duty).
  4. Every `remind_every`, a reminder to everyone told so far.
When it resolves: one "resolved" message to everyone who was told.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.models.model import Alert, NotificationPurpose, RoomContact
from app.service.rules import is_on_duty


@dataclass(frozen=True)
class Recipient:
    room_contact_id: int | None
    address: str


@dataclass(frozen=True)
class Policy:
    notify_after: timedelta
    escalate_after: timedelta
    remind_every: timedelta


@dataclass(frozen=True)
class Action:
    purpose: NotificationPurpose
    recipients: tuple[Recipient, ...]


def pick_next(
    contacts: Sequence[RoomContact],
    already_told: set[int | None],
    now: datetime,
    zone: ZoneInfo,
) -> RoomContact | None:
    """The next contact in order who hasn't been told, preferring those on
    duty. None when everyone has been told."""
    remaining = [c for c in contacts if c.id not in already_told]
    for contact in remaining:
        if is_on_duty(
            contact.days, contact.on_duty_from, contact.on_duty_to, now, zone
        ):
            return contact
    return remaining[0] if remaining else None


def next_action(
    alert: Alert,
    contacts: Sequence[RoomContact],
    told: Sequence[Recipient],
    now: datetime,
    policy: Policy,
    zone: ZoneInfo,
    muted: bool,
) -> Action | None:
    """The one message (to one or more people) due now, if any.

    contacts: the room's current contacts, in order.
    told: who got the alert or an escalation so far, in order.
    """
    if alert.resolved_at is not None:
        if told and alert.resolution_notified_at is None:
            return Action(NotificationPurpose.RESOLVED, tuple(told))
        return None
    if muted:
        return None

    told_ids = {r.room_contact_id for r in told}
    if not told:
        if now - alert.opened_at < policy.notify_after:
            return None
        first = pick_next(contacts, told_ids, now, zone)
        if first is None:
            return None  # a room always has contacts; nothing to do otherwise
        return Action(NotificationPurpose.ALERT, (_recipient(first),))

    if (
        alert.acknowledged_at is None
        and alert.last_escalated_at is not None
        and now - alert.last_escalated_at >= policy.escalate_after
    ):
        following = pick_next(contacts, told_ids, now, zone)
        if following is not None:
            return Action(NotificationPurpose.ESCALATION, (_recipient(following),))

    last_reminded = alert.last_reminder_at or alert.first_notified_at
    if last_reminded is not None and now - last_reminded >= policy.remind_every:
        return Action(NotificationPurpose.REMINDER, tuple(told))
    return None


def _recipient(contact: RoomContact) -> Recipient:
    return Recipient(room_contact_id=contact.id, address=contact.address)

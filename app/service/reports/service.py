"""Batch reports: the proof a client hands to an auditor.

Everything is computed from stored readings and alerts at the moment the
report is asked for; nothing is cached, so a report can be regenerated and
checked at any time.
"""

import html
from collections import defaultdict
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import (
    Alert,
    AlertKind,
    AlertNotification,
    Batch,
    Client,
    Room,
    Sensor,
    SensorReading,
)
from app.schemas.admin import BatchOut
from app.schemas.reports import (
    BatchReport,
    ExcursionOut,
    MessageSent,
    NoteOut,
    TemperatureStats,
)
from app.service.alerts.service import excursion_readings, notes_for
from app.service.errors import NotFoundError
from app.service.rules import TEMPERATURE, excursion
from app.service.sensors.state import rules_for


async def get_batch(
    session: AsyncSession, batch_id: int, client_id: int | None
) -> Batch:
    """The batch; with client_id, only if it is that client's (another
    client's batch looks exactly like a missing one)."""
    batch = await session.get(Batch, batch_id)
    if batch is None or (client_id is not None and batch.client_id != client_id):
        raise NotFoundError(f"Batch {batch_id} not found")
    return batch


async def batch_excursions(
    session: AsyncSession, batch: Batch, now: datetime
) -> list[ExcursionOut]:
    """Alerts in the batch's room that overlap the batch's stay."""
    end = batch.end_at or now
    alerts = list(
        (
            await session.scalars(
                select(Alert)
                .where(
                    Alert.room_number == batch.room_number,
                    Alert.opened_at < end,
                    or_(
                        Alert.resolved_at.is_(None), Alert.resolved_at > batch.start_at
                    ),
                )
                .order_by(Alert.opened_at, Alert.id)
            )
        ).all()
    )
    if not alerts:
        return []
    ids = [a.id for a in alerts]

    messages: defaultdict[int, list[MessageSent]] = defaultdict(list)
    for n in await session.scalars(
        select(AlertNotification)
        .where(AlertNotification.alert_id.in_(ids))
        .order_by(AlertNotification.sent_at, AlertNotification.id)
    ):
        messages[n.alert_id].append(MessageSent(purpose=n.purpose, sent_at=n.sent_at))
    notes: defaultdict[int, list[NoteOut]] = defaultdict(list)
    for note in await notes_for(session, ids):
        notes[note.alert_id].append(NoteOut(text=note.text, created_at=note.created_at))

    room = await session.get(Room, batch.room_number)
    assert room is not None
    result = []
    for alert in alerts:
        sensor = await session.get(Sensor, alert.sensor_id)
        assert sensor is not None
        until = alert.resolved_at or now
        worst, degree_minutes = alert.worst_value, alert.degree_minutes
        if alert.kind == AlertKind.OUT_OF_RANGE and alert.resolved_at is None:
            # Still open: summarise what has happened so far.
            summary = excursion(
                await excursion_readings(
                    session, alert.sensor_id, alert.opened_at, now
                ),
                now,
                await rules_for(session, sensor, room),
            )
            worst, degree_minutes = summary.worst_value, summary.degree_minutes
        result.append(
            ExcursionOut(
                alert_id=alert.id,
                sensor_id=alert.sensor_id,
                type_of_sensor=sensor.type_of_sensor,
                kind=alert.kind,
                opened_at=alert.opened_at,
                resolved_at=alert.resolved_at,
                duration_minutes=round(
                    (until - alert.opened_at).total_seconds() / 60, 1
                ),
                worst_value=worst,
                degree_minutes=degree_minutes,
                acknowledged_at=alert.acknowledged_at,
                messages=messages[alert.id],
                corrective_actions=notes[alert.id],
            )
        )
    return result


async def _temperature_stats(
    session: AsyncSession, room: Room, start: datetime, end: datetime
) -> TemperatureStats:
    row = (
        await session.execute(
            select(
                func.count(SensorReading.id),
                func.min(SensorReading.temperature),
                func.max(SensorReading.temperature),
                func.avg(SensorReading.temperature),
            ).where(
                SensorReading.room_number == room.room_number,
                SensorReading.type_of_sensor == TEMPERATURE,
                SensorReading.received_at >= start,
                SensorReading.received_at < end,
            )
        )
    ).one()
    count, low, high, average = row
    return TemperatureStats(
        readings=count,
        min_c=low,
        max_c=high,
        average_c=round(float(average), 2) if average is not None else None,
        range_min_c=room.min_c,
        range_max_c=room.max_c,
    )


def _overlap_minutes(
    excursions: list[ExcursionOut], start: datetime, end: datetime
) -> float:
    """Minutes within [start, end) with at least one out-of-range alert open
    (overlapping alerts on several sensors are counted once)."""
    spans = sorted(
        (max(e.opened_at, start), min(e.resolved_at or end, end))
        for e in excursions
        if e.kind == AlertKind.OUT_OF_RANGE
    )
    total = 0.0
    current_start, current_end = None, None
    for s, e in spans:
        if e <= s:
            continue
        if current_end is None or s > current_end:
            if current_start is not None and current_end is not None:
                total += (current_end - current_start).total_seconds()
            current_start, current_end = s, e
        else:
            current_end = max(current_end, e)
    if current_start is not None and current_end is not None:
        total += (current_end - current_start).total_seconds()
    return round(total / 60, 1)


async def batch_report(
    session: AsyncSession, batch_id: int, client_id: int | None, now: datetime
) -> BatchReport:
    batch = await get_batch(session, batch_id, client_id)
    room = await session.get(Room, batch.room_number)
    client = await session.get(Client, batch.client_id)
    assert room is not None and client is not None
    end = batch.end_at or now
    excursions = await batch_excursions(session, batch, now)
    return BatchReport(
        batch=BatchOut.model_validate(batch),
        client_name=client.name,
        room_name=room.name,
        period_start=batch.start_at,
        period_end=end,
        still_in_room=batch.end_at is None,
        generated_at=now,
        temperature=await _temperature_stats(session, room, batch.start_at, end),
        excursions=excursions,
        time_out_of_range_minutes=_overlap_minutes(excursions, batch.start_at, end),
    )


# --- Printable report ----------------------------------------------------------------


def _fmt(moment: datetime | None) -> str:
    return f"{moment:%Y-%m-%d %H:%M %Z}" if moment else "still open"


def _num(value: float | None, unit: str = "") -> str:
    return "–" if value is None else f"{value:g} {unit}".strip()


def report_html(report: BatchReport) -> str:
    """A self-contained page to print or save as PDF from a browser."""
    e = html.escape
    t = report.temperature
    rows = "".join(
        "<tr>"
        f"<td>#{x.alert_id}</td><td>{e(x.sensor_id)}</td>"
        f"<td>{e(x.kind.replace('_', ' '))}</td>"
        f"<td>{_fmt(x.opened_at)}</td><td>{_fmt(x.resolved_at)}</td>"
        f"<td>{x.duration_minutes:g}</td><td>{_num(x.worst_value)}</td>"
        f"<td>{_num(x.degree_minutes)}</td>"
        f"<td>{len(x.messages)}</td>"
        f"<td>{'<br>'.join(e(n.text) for n in x.corrective_actions) or '–'}</td>"
        "</tr>"
        for x in report.excursions
    )
    excursions = (
        "<table><thead><tr><th>Alert</th><th>Sensor</th><th>Kind</th>"
        "<th>Started</th><th>Ended</th><th>Minutes</th><th>Worst</th>"
        "<th>Degree-min</th><th>Messages</th><th>Corrective actions</th>"
        f"</tr></thead><tbody>{rows}</tbody></table>"
        if rows
        else "<p>No excursions: the room stayed within its limits.</p>"
    )
    end = "still in the room" if report.still_in_room else _fmt(report.period_end)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Batch report: {e(report.batch.label)}</title>
<style>
 body {{ font: 14px/1.45 system-ui, sans-serif; margin: 2rem auto; max-width: 60rem;
        color: #1a1a1a; }}
 h1 {{ font-size: 1.4rem; margin-bottom: .2rem; }}
 .meta {{ color: #555; margin-top: 0; }}
 dl {{ display: grid; grid-template-columns: max-content 1fr; gap: .3rem 1.2rem; }}
 dt {{ font-weight: 600; }}
 table {{ border-collapse: collapse; width: 100%; font-size: 12.5px; }}
 th, td {{ border: 1px solid #ccc; padding: .35rem .5rem; text-align: left;
          vertical-align: top; }}
 th {{ background: #f3f3f3; }}
 @media print {{ body {{ margin: 0; }} }}
</style></head><body>
<h1>Cold storage report: {e(report.batch.label)}</h1>
<p class="meta">Generated {_fmt(report.generated_at)}. Times are UTC.</p>
<dl>
 <dt>Client</dt><dd>{e(report.client_name)}</dd>
 <dt>Room</dt><dd>{report.batch.room_number}, {e(report.room_name)}</dd>
 <dt>In the room</dt><dd>{_fmt(report.period_start)} to {end}</dd>
 <dt>Safe range</dt><dd>{t.range_min_c:g}–{t.range_max_c:g} °C</dd>
 <dt>Temperature</dt><dd>min {_num(t.min_c, "°C")}, max {_num(t.max_c, "°C")},
   average {_num(t.average_c, "°C")} ({t.readings} readings)</dd>
 <dt>Time out of range</dt><dd>{report.time_out_of_range_minutes:g} minutes</dd>
</dl>
<h2>Excursions</h2>
{excursions}
</body></html>
"""

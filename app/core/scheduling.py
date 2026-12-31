from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.appointment import Appointment, AppointmentStatus
from app.models.appointment_event import AppointmentEvent
from app.models.availability_override import AvailabilityOverride
from app.models.availability_rule import AvailabilityRule

Interval = tuple[datetime, datetime]


def resolve_local_bound(
    day: date,
    t: time,
    tz: ZoneInfo,
    *,
    pick_later: bool = False,
) -> datetime | None:
    """Resolve a local wall-clock time to a timezone-aware datetime.

    Returns None for nonexistent times during DST "spring forward" transitions.
    During DST "fall back" ambiguous hours, fold=0 picks the earlier instant
    and pick_later=True picks the later instant.
    """
    naive = datetime.combine(day, t)
    dt0 = naive.replace(tzinfo=tz, fold=0)
    if dt0.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None) != naive:
        return None
    if pick_later:
        dt1 = naive.replace(tzinfo=tz, fold=1)
        if dt1.astimezone(timezone.utc) > dt0.astimezone(timezone.utc):
            return dt1
    return dt0


def rule_interval_utc(
    rule_date: date,
    rule: AvailabilityRule,
    tz: ZoneInfo,
) -> Interval | None:
    """Convert one AvailabilityRule anchored on rule_date into a UTC interval."""
    if rule_date.weekday() != rule.day_of_week or not rule.is_active:
        return None
    end_date = rule_date + (
        timedelta(days=1) if rule.end_time <= rule.start_time else timedelta(0)
    )
    start_local = resolve_local_bound(rule_date, rule.start_time, tz, pick_later=False)
    end_local = resolve_local_bound(end_date, rule.end_time, tz, pick_later=True)
    if start_local is None or end_local is None:
        return None
    start_utc = start_local.astimezone(timezone.utc)
    end_utc = end_local.astimezone(timezone.utc)
    return (start_utc, end_utc) if end_utc > start_utc else None


def fits_rule(
    start_at: datetime,
    end_at: datetime,
    rule: AvailabilityRule,
    tz: ZoneInfo,
) -> bool:
    """Check whether a UTC interval lies completely inside one rule (overnight & DST safe)."""
    start_utc = start_at.astimezone(timezone.utc)
    end_utc = end_at.astimezone(timezone.utc)
    local_start_date = start_utc.astimezone(tz).date()
    for offset in (-1, 0, 1):
        win = rule_interval_utc(local_start_date + timedelta(days=offset), rule, tz)
        if win is not None and win[0] <= start_utc and end_utc <= win[1]:
            return True
    return False


def merge_intervals(intervals: list[Interval]) -> list[Interval]:
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda pair: (pair[0], pair[1]))
    merged: list[Interval] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            if end > prev_end:
                merged[-1] = (prev_start, end)
        else:
            merged.append((start, end))
    return merged


def subtract_intervals(base: list[Interval], blocked: list[Interval]) -> list[Interval]:
    if not base or not blocked:
        return base
    blocked_merged = merge_intervals(blocked)
    result: list[Interval] = []
    for b_start, b_end in base:
        segments: list[Interval] = [(b_start, b_end)]
        for x_start, x_end in blocked_merged:
            next_segments: list[Interval] = []
            for s_start, s_end in segments:
                if x_end <= s_start or x_start >= s_end:
                    next_segments.append((s_start, s_end))
                else:
                    if x_start > s_start:
                        next_segments.append((s_start, x_start))
                    if x_end < s_end:
                        next_segments.append((x_end, s_end))
            segments = next_segments
            if not segments:
                break
        result.extend(segments)
    return result


def build_open_intervals(
    anchor_date: date,
    tz: ZoneInfo,
    rules: list[AvailabilityRule],
    overrides: list[AvailabilityOverride],
) -> list[Interval]:
    """Compute effective open UTC intervals around anchor_date.

    Extra-hour overrides (is_available=True) add to weekly rules;
    blocked overrides (is_available=False) take precedence over both.
    """
    candidates: list[Interval] = []
    for offset in (-1, 0, 1):
        d = anchor_date + timedelta(days=offset)
        for rule in rules:
            win = rule_interval_utc(d, rule, tz)
            if win is not None:
                candidates.append(win)

    blocked: list[Interval] = []
    for ov in overrides:
        ov_range = (
            ov.start_at.astimezone(timezone.utc),
            ov.end_at.astimezone(timezone.utc),
        )
        if ov_range[1] <= ov_range[0]:
            continue
        if ov.is_available:
            candidates.append(ov_range)
        else:
            blocked.append(ov_range)

    merged = merge_intervals(candidates)
    return subtract_intervals(merged, blocked)


def is_within_open_intervals(
    start_at: datetime,
    end_at: datetime,
    open_intervals: list[Interval],
) -> bool:
    s_utc = start_at.astimezone(timezone.utc)
    e_utc = end_at.astimezone(timezone.utc)
    return any(o_start <= s_utc and e_utc <= o_end for o_start, o_end in open_intervals)


def overlaps_busy_with_buffer(
    start_at: datetime,
    end_at: datetime,
    busy_appointments: list[Appointment],
    buffer_minutes: int,
) -> bool:
    s_utc = start_at.astimezone(timezone.utc)
    e_utc = end_at.astimezone(timezone.utc)
    buf = timedelta(minutes=max(0, buffer_minutes))
    for appt in busy_appointments:
        b_start = appt.start_at.astimezone(timezone.utc) - buf
        b_end = appt.end_at.astimezone(timezone.utc) + buf
        if s_utc < b_end and b_start < e_utc:
            return True
    return False


def compute_available_slots(
    *,
    target_date: date,
    tz: ZoneInfo,
    rules: list[AvailabilityRule],
    overrides: list[AvailabilityOverride],
    busy_appointments: list[Appointment],
    duration_minutes: int,
    step_minutes: int,
    buffer_minutes: int,
    now: datetime,
    min_lead_time_minutes: int,
    max_booking_horizon_days: int,
) -> list[dict]:
    day_start_utc = datetime.combine(target_date, time.min, tzinfo=tz).astimezone(
        timezone.utc
    )
    day_end_utc = datetime.combine(
        target_date + timedelta(days=1), time.min, tzinfo=tz
    ).astimezone(timezone.utc)

    duration = timedelta(minutes=duration_minutes)
    step = timedelta(minutes=max(5, step_minutes))
    buf = timedelta(minutes=max(0, buffer_minutes))
    earliest = now.astimezone(timezone.utc) + timedelta(minutes=min_lead_time_minutes)
    latest = now.astimezone(timezone.utc) + timedelta(days=max_booking_horizon_days)

    open_intervals = build_open_intervals(target_date, tz, rules, overrides)
    busy_padded = merge_intervals(
        [
            (
                a.start_at.astimezone(timezone.utc) - buf,
                a.end_at.astimezone(timezone.utc) + buf,
            )
            for a in busy_appointments
        ]
    )

    slots: list[dict] = []
    for o_start, o_end in open_intervals:
        cursor = o_start
        while cursor < day_start_utc:
            cursor += step
        while cursor < day_end_utc and cursor + duration <= o_end:
            slot_end = cursor + duration
            if earliest <= cursor <= latest:
                conflicts = any(
                    cursor < b_end and b_start < slot_end
                    for b_start, b_end in busy_padded
                )
                if not conflicts:
                    slots.append(
                        {
                            "start_at": cursor,
                            "end_at": slot_end,
                            "local_start": cursor.astimezone(tz).isoformat(),
                            "local_end": slot_end.astimezone(tz).isoformat(),
                        }
                    )
            cursor += step

    return slots


def record_appointment_event(
    db: Session,
    *,
    appointment_id: int,
    from_status: str | None,
    to_status: str,
    actor_user_id: int | None = None,
    reason: str | None = None,
) -> None:
    db.add(
        AppointmentEvent(
            appointment_id=appointment_id,
            actor_user_id=actor_user_id,
            from_status=from_status,
            to_status=to_status,
            reason=reason,
        )
    )


def expire_pending_appointments(
    db: Session,
    *,
    provider_id: int | None = None,
    client_id: int | None = None,
    now: datetime | None = None,
) -> int:
    """Cancel expired pending holds (using SKIP LOCKED to avoid contention/deadlocks)."""
    cutoff = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stmt = (
        select(Appointment)
        .where(
            Appointment.status == AppointmentStatus.PENDING,
            Appointment.expires_at.is_not(None),
            Appointment.expires_at <= cutoff,
        )
        .order_by(Appointment.id)
        .with_for_update(skip_locked=True)
    )

    if provider_id is not None and client_id is not None:
        stmt = stmt.where(
            or_(
                Appointment.provider_id == provider_id,
                Appointment.client_id == client_id,
            )
        )
    elif provider_id is not None:
        stmt = stmt.where(Appointment.provider_id == provider_id)
    elif client_id is not None:
        stmt = stmt.where(Appointment.client_id == client_id)

    expired = list(db.scalars(stmt).all())
    if not expired:
        return 0

    for appt in expired:
        old_status = (
            appt.status.value if hasattr(appt.status, "value") else str(appt.status)
        )
        appt.status = AppointmentStatus.CANCELLED
        record_appointment_event(
            db,
            appointment_id=appt.id,
            from_status=old_status,
            to_status=AppointmentStatus.CANCELLED.value,
            actor_user_id=None,
            reason="expired",
        )
    db.commit()
    return len(expired)
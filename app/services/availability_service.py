"""When can a professional be booked?

Working hours, breaks and days off are stored as *local* wall-clock
values (e.g. "Mondays 09:00-18:00"). Appointments are stored in UTC.
Every function here converts between the two at the edge, using the
business timezone, so DST changes are handled by zoneinfo, not by us.
"""

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy.orm import Session

from app.core.config import BUSINESS_TIMEZONE
from app.core.errors import OutsideWorkingHoursError, ProfessionalUnavailableError
from app.models.appointment import ACTIVE_STATUSES, Appointment
from app.models.professional import Break, Professional, TimeOff, WorkingHours
from app.models.service import Service

Interval = tuple[datetime, datetime]


def _local_to_utc(day: date, wall_clock: time) -> datetime:
    return datetime.combine(day, wall_clock, tzinfo=BUSINESS_TIMEZONE).astimezone(timezone.utc)


def get_working_window(db: Session, professional_id: int, day: date) -> Interval | None:
    """The professional's opening window for one date, in UTC, or None
    if they don't work that day (no hours for the weekday, or time off)."""
    is_day_off = (
        db.query(TimeOff.id)
        .filter(TimeOff.professional_id == professional_id, TimeOff.date == day)
        .first()
        is not None
    )
    if is_day_off:
        return None

    hours = (
        db.query(WorkingHours)
        .filter(
            WorkingHours.professional_id == professional_id,
            WorkingHours.weekday == day.weekday(),
        )
        .one_or_none()
    )
    if hours is None:
        return None
    return _local_to_utc(day, hours.start_time), _local_to_utc(day, hours.end_time)


def get_break_intervals(db: Session, professional_id: int, day: date) -> list[Interval]:
    breaks = (
        db.query(Break)
        .filter(Break.professional_id == professional_id, Break.weekday == day.weekday())
        .all()
    )
    return [(_local_to_utc(day, b.start_time), _local_to_utc(day, b.end_time)) for b in breaks]


def has_overlap(
    db: Session,
    professional_id: int,
    start_time: datetime,
    end_time: datetime,
    exclude_appointment_id: int | None = None,
) -> bool:
    """
    Two half-open ranges [start1, end1) and [start2, end2) overlap exactly
    when:

        start1 < end2  AND  start2 < end1

    Why: they do NOT overlap only in two cases - the new appointment ends
    before/when the existing one starts (end1 <= start2), or it starts
    after/when the existing one ends (start1 >= end2). Negating that
    (De Morgan) gives the condition above.

    Only active (scheduled/confirmed) appointments of the *same
    professional* count. A cancelled appointment must not block a new
    booking, and two professionals can work at the same time.

    exclude_appointment_id is used by reschedule: the appointment being
    moved currently occupies its own old slot, so it must not be counted
    as a conflict against itself.
    """
    query = db.query(Appointment.id).filter(
        Appointment.professional_id == professional_id,
        Appointment.status.in_(ACTIVE_STATUSES),
        Appointment.start_time < end_time,
        Appointment.end_time > start_time,
    )
    if exclude_appointment_id is not None:
        query = query.filter(Appointment.id != exclude_appointment_id)

    return query.first() is not None


def ensure_within_availability(
    db: Session, professional_id: int, start_time: datetime, end_time: datetime
) -> None:
    """Raises if [start, end) is outside working hours, on a day off, or
    touches a break. Does not check other appointments (see has_overlap)."""
    local_start = start_time.astimezone(BUSINESS_TIMEZONE)
    local_end = end_time.astimezone(BUSINESS_TIMEZONE)
    if local_start.date() != local_end.date():
        raise OutsideWorkingHoursError("An appointment must start and end on the same day")

    day = local_start.date()
    is_day_off = (
        db.query(TimeOff.id)
        .filter(TimeOff.professional_id == professional_id, TimeOff.date == day)
        .first()
        is not None
    )
    if is_day_off:
        raise ProfessionalUnavailableError()

    window = get_working_window(db, professional_id, day)
    if window is None or not (window[0] <= start_time and end_time <= window[1]):
        raise OutsideWorkingHoursError()

    for break_start, break_end in get_break_intervals(db, professional_id, day):
        if start_time < break_end and break_start < end_time:
            raise OutsideWorkingHoursError("The appointment overlaps the professional's break")


def find_available_slots(
    db: Session, professional: Professional, service: Service, day: date
) -> list[Interval]:
    """
    Free-time-between-busy-intervals scan:

    1. Start with one big "free" window: the professional's working hours
       for that day (nothing at all if it's a day off / non-working day).
    2. Collect the "busy" intervals: their active appointments that
       overlap the window, plus their breaks for that weekday. Sort them.
    3. Walk through them left to right with a moving `cursor`. Any gap
       between the cursor and the next busy interval's start is free time;
       chop that gap into back-to-back slots the length of this service's
       duration. Then jump the cursor past the busy interval
       (cursor = max(cursor, busy.end) - the max() matters if a later
       interval is fully contained inside an earlier one).
    4. Whatever's left after the last busy interval, up to closing time,
       is free too.

    This is the same "merge/scan intervals" pattern behind classic
    "meeting rooms" / "find free time" interview questions.
    """
    window = get_working_window(db, professional.id, day)
    if window is None:
        return []
    window_start, window_end = window

    duration = timedelta(minutes=service.duration_minutes)

    now = datetime.now(timezone.utc)
    if window_start < now:
        # Don't offer slots that are already in the past. Jump to the next
        # point on the service's grid (opening time + k * duration) rather
        # than to `now` itself, which would offer odd start times like
        # 14:37:12 that are stale a moment later.
        steps = -(-(now - window_start) // duration)  # ceiling division
        window_start += steps * duration
    if window_start >= window_end:
        return []

    appointments = (
        db.query(Appointment.start_time, Appointment.end_time)
        .filter(
            Appointment.professional_id == professional.id,
            Appointment.status.in_(ACTIVE_STATUSES),
            Appointment.start_time < window_end,
            Appointment.end_time > window_start,
        )
        .all()
    )
    busy = sorted(
        [(a.start_time, a.end_time) for a in appointments]
        + get_break_intervals(db, professional.id, day)
    )

    def slots_in_gap(gap_start: datetime, gap_end: datetime) -> list[Interval]:
        slots = []
        slot_start = gap_start
        while slot_start + duration <= gap_end:
            slots.append((slot_start, slot_start + duration))
            slot_start += duration
        return slots

    free_slots: list[Interval] = []
    cursor = window_start

    for busy_start, busy_end in busy:
        if cursor < busy_start:
            free_slots += slots_in_gap(cursor, min(busy_start, window_end))
        cursor = max(cursor, busy_end)
        if cursor >= window_end:
            break

    if cursor < window_end:
        free_slots += slots_in_gap(cursor, window_end)

    return free_slots


def local_day_bounds_utc(day: date) -> Interval:
    """Turns a calendar day (business's local timezone) into a
    [start, end) UTC datetime range, for filtering start_time by date."""
    start_local = datetime.combine(day, time.min, tzinfo=BUSINESS_TIMEZONE)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)

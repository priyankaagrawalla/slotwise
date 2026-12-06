"""Booking, cancelling, rescheduling and status changes.

Concurrency, in two layers:

1. Before checking for overlaps, the professional's row is locked with
   SELECT ... FOR UPDATE. Two bookings for the same professional are
   therefore handled one after the other, so the second one sees the
   first one's appointment and gets a clean "slot taken" error. Bookings
   for *different* professionals don't block each other.
2. The ex_appointments_no_overlap exclusion constraint in Postgres is the
   backstop: even if some code path skipped step 1, the database refuses
   the overlapping row, and that IntegrityError is translated into the
   same 409 here.
"""

import hashlib
import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Query, Session, joinedload

from app.core.config import BUSINESS_TIMEZONE, settings
from app.core.errors import (
    AppointmentAlreadyStartedError,
    AppointmentInPastError,
    AppointmentNotStartedError,
    AppointmentOverlapError,
    CancellationCutoffError,
    IdempotencyKeyReusedError,
    InvalidStatusTransitionError,
    NotFoundError,
    OutsideWorkingHoursError,
    PermissionDeniedError,
    ServiceNotOfferedError,
)
from app.models.appointment import ACTIVE_STATUSES, Appointment, AppointmentStatus
from app.models.idempotency import IdempotencyKey
from app.models.professional import Professional
from app.models.service import Service
from app.models.user import User, UserRole
from app.services.availability_service import (
    ensure_within_availability,
    has_overlap,
    local_day_bounds_utc,
)
from app.services.slot_cache import invalidate_professional_slots

logger = logging.getLogger(__name__)

# Re-exported so existing imports (tests, routers) keep working.
__all__ = [
    "BUSINESS_TIMEZONE",
    "AppointmentInPastError",
    "AppointmentOverlapError",
    "OutsideWorkingHoursError",
    "has_overlap",
]

# The appointment lifecycle. Anything not listed here is refused with 409.
#
#   scheduled --> confirmed --> completed
#       |             |-------> no_show
#       |             v
#       +-------> cancelled
ALLOWED_TRANSITIONS: dict[AppointmentStatus, set[AppointmentStatus]] = {
    AppointmentStatus.SCHEDULED: {AppointmentStatus.CONFIRMED, AppointmentStatus.CANCELLED},
    AppointmentStatus.CONFIRMED: {
        AppointmentStatus.COMPLETED,
        AppointmentStatus.NO_SHOW,
        AppointmentStatus.CANCELLED,
    },
    AppointmentStatus.COMPLETED: set(),
    AppointmentStatus.CANCELLED: set(),
    AppointmentStatus.NO_SHOW: set(),
}

EXCLUSION_CONSTRAINT = "ex_appointments_no_overlap"
IDEMPOTENCY_CONSTRAINT = "uq_idempotency_keys_user_key"


# --- small helpers ---


def calculate_end_time(start_time: datetime, service: Service) -> datetime:
    return start_time + timedelta(minutes=service.duration_minutes)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _violated_constraint(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def _lock_professional(db: Session, professional_id: int) -> Professional:
    """SELECT ... FOR UPDATE on the professional: serialises every write to
    that professional's calendar until the current transaction ends."""
    professional = (
        db.query(Professional)
        .filter(Professional.id == professional_id)
        .with_for_update()
        .one_or_none()
    )
    if professional is None:
        raise NotFoundError("Professional not found")
    return professional


def _commit_appointment_write(db: Session) -> None:
    """Commit, turning a lost race on the exclusion constraint into the
    same 409 the friendly overlap check gives."""
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if _violated_constraint(exc) == EXCLUSION_CONSTRAINT:
            raise AppointmentOverlapError() from exc
        raise


def is_staff_for(appointment: Appointment, actor: User) -> bool:
    """Admins, and the professional the appointment is booked with."""
    if actor.role == UserRole.ADMIN:
        return True
    return (
        actor.role == UserRole.PROFESSIONAL
        and appointment.professional is not None
        and appointment.professional.user_id == actor.id
    )


def get_appointment_for_actor(
    db: Session, appointment_id: int, actor: User, for_update: bool = False
) -> Appointment:
    """Load an appointment the actor is allowed to see/manage: its owner,
    the assigned professional, or an admin. 404 if it doesn't exist, 403
    if it belongs to someone else.

    for_update=True row-locks it until commit, so e.g. a confirm and a
    cancel arriving together can't both read "scheduled" and both win."""
    query = (
        db.query(Appointment)
        .options(joinedload(Appointment.service), joinedload(Appointment.professional))
        .filter(Appointment.id == appointment_id)
    )
    if for_update:
        query = query.with_for_update(of=Appointment)
    appointment = query.one_or_none()
    if appointment is None:
        raise NotFoundError("Appointment not found")
    if appointment.user_id != actor.id and not is_staff_for(appointment, actor):
        raise PermissionDeniedError("You can only manage your own appointments")
    return appointment


def validate_appointment_time(
    db: Session,
    professional_id: int,
    start_time: datetime,
    end_time: datetime,
    exclude_appointment_id: int | None = None,
) -> None:
    if start_time < _now():
        raise AppointmentInPastError()

    ensure_within_availability(db, professional_id, start_time, end_time)

    if has_overlap(
        db, professional_id, start_time, end_time, exclude_appointment_id=exclude_appointment_id
    ):
        raise AppointmentOverlapError()


def _ensure_can_change(appointment: Appointment, actor: User) -> None:
    """Shared by cancel and reschedule: not once it has started, and
    customers must respect the cutoff window."""
    time_left = appointment.start_time - _now()
    if time_left <= timedelta(0):
        raise AppointmentAlreadyStartedError()
    if not is_staff_for(appointment, actor) and time_left < timedelta(
        hours=settings.cancellation_cutoff_hours
    ):
        raise CancellationCutoffError(
            f"Appointments can't be changed less than "
            f"{settings.cancellation_cutoff_hours} hours before they start"
        )


def _ensure_transition(appointment: Appointment, new_status: AppointmentStatus) -> None:
    if new_status not in ALLOWED_TRANSITIONS[appointment.status]:
        raise InvalidStatusTransitionError(
            f"Cannot change an appointment from '{appointment.status.value}' "
            f"to '{new_status.value}'"
        )


# --- booking ---


def _request_hash(service_id: int, professional_id: int, start_time: datetime) -> str:
    body = {
        "service_id": service_id,
        "professional_id": professional_id,
        "start_time": start_time.astimezone(timezone.utc).isoformat(),
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _replay(db: Session, record: IdempotencyKey, request_hash: str) -> Appointment:
    if record.request_hash != request_hash:
        raise IdempotencyKeyReusedError()
    return db.get(Appointment, record.appointment_id)


def _find_idempotency_record(db: Session, user_id: int, key: str) -> IdempotencyKey | None:
    return (
        db.query(IdempotencyKey)
        .filter(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key)
        .one_or_none()
    )


def create_appointment(
    db: Session,
    user: User,
    service: Service,
    professional_id: int,
    start_time: datetime,
    idempotency_key: str | None = None,
) -> tuple[Appointment, bool]:
    """Returns (appointment, replayed). replayed=True means this was a
    retry of an earlier request with the same Idempotency-Key, and the
    original appointment is returned instead of booking a second one."""
    request_hash = _request_hash(service.id, professional_id, start_time)

    professional = _lock_professional(db, professional_id)

    # Checked *after* taking the lock: a concurrent retry with the same key
    # for the same professional has committed by the time we get here.
    if idempotency_key:
        record = _find_idempotency_record(db, user.id, idempotency_key)
        if record is not None:
            return _replay(db, record, request_hash), True

    if not professional.is_active:
        raise NotFoundError("Professional not found")
    if service not in professional.services:
        raise ServiceNotOfferedError()

    end_time = calculate_end_time(start_time, service)
    validate_appointment_time(db, professional.id, start_time, end_time)

    appointment = Appointment(
        user_id=user.id,
        service_id=service.id,
        professional_id=professional.id,
        start_time=start_time,
        end_time=end_time,
        status=AppointmentStatus.SCHEDULED,
    )
    user_id = user.id  # read before a possible rollback expires `user`
    try:
        db.add(appointment)
        db.flush()  # INSERT now: assigns the id, and fires the exclusion constraint
        if idempotency_key:
            db.add(
                IdempotencyKey(
                    user_id=user_id,
                    key=idempotency_key,
                    request_hash=request_hash,
                    appointment_id=appointment.id,
                )
            )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        constraint = _violated_constraint(exc)
        if constraint == EXCLUSION_CONSTRAINT:
            raise AppointmentOverlapError() from exc
        # Same key used concurrently for a *different* professional: the
        # other request won the unique constraint. Answer like a retry.
        if idempotency_key and constraint == IDEMPOTENCY_CONSTRAINT:
            record = _find_idempotency_record(db, user_id, idempotency_key)
            if record is not None:
                return _replay(db, record, request_hash), True
        raise

    db.refresh(appointment)
    invalidate_professional_slots(professional.id)
    logger.info(
        "appointment booked",
        extra={
            "appointment_id": appointment.id,
            "user_id": user.id,
            "professional_id": professional.id,
            "service_id": service.id,
        },
    )
    return appointment, False


# --- lifecycle ---


def cancel_appointment(
    db: Session, appointment: Appointment, actor: User, reason: str | None = None
) -> Appointment:
    # Soft delete: flip the status, never remove the row. Keeps the
    # appointment's history around instead of destroying data that
    # already happened.
    _ensure_transition(appointment, AppointmentStatus.CANCELLED)
    _ensure_can_change(appointment, actor)

    appointment.status = AppointmentStatus.CANCELLED
    appointment.cancelled_at = _now()
    appointment.cancellation_reason = reason
    db.commit()
    db.refresh(appointment)

    invalidate_professional_slots(appointment.professional_id)
    logger.info(
        "appointment cancelled",
        extra={"appointment_id": appointment.id, "actor_id": actor.id},
    )
    return appointment


def reschedule_appointment(
    db: Session, appointment: Appointment, actor: User, new_start_time: datetime
) -> Appointment:
    if appointment.status not in ACTIVE_STATUSES:
        raise InvalidStatusTransitionError(
            f"Cannot reschedule a '{appointment.status.value}' appointment"
        )
    _ensure_can_change(appointment, actor)

    _lock_professional(db, appointment.professional_id)

    # Keep the originally booked duration, even if the service's default
    # duration has since changed - the customer agreed to this length.
    duration = appointment.end_time - appointment.start_time
    new_end_time = new_start_time + duration

    validate_appointment_time(
        db,
        appointment.professional_id,
        new_start_time,
        new_end_time,
        exclude_appointment_id=appointment.id,
    )

    appointment.start_time = new_start_time
    appointment.end_time = new_end_time
    # A new time needs a new confirmation and a new reminder.
    appointment.status = AppointmentStatus.SCHEDULED
    appointment.reminder_sent_at = None
    _commit_appointment_write(db)
    db.refresh(appointment)

    invalidate_professional_slots(appointment.professional_id)
    logger.info(
        "appointment rescheduled",
        extra={"appointment_id": appointment.id, "actor_id": actor.id},
    )
    return appointment


def change_status(
    db: Session, appointment: Appointment, actor: User, new_status: AppointmentStatus
) -> Appointment:
    """Staff-only transitions: confirm, complete, no-show."""
    if not is_staff_for(appointment, actor):
        raise PermissionDeniedError(
            "Only the assigned professional or an admin can change the status"
        )
    _ensure_transition(appointment, new_status)

    started = appointment.start_time <= _now()
    if new_status in (AppointmentStatus.COMPLETED, AppointmentStatus.NO_SHOW) and not started:
        raise AppointmentNotStartedError()
    if new_status == AppointmentStatus.CONFIRMED and started:
        raise AppointmentAlreadyStartedError()

    appointment.status = new_status
    db.commit()
    db.refresh(appointment)

    if new_status == AppointmentStatus.NO_SHOW:
        invalidate_professional_slots(appointment.professional_id)
    logger.info(
        "appointment status changed",
        extra={
            "appointment_id": appointment.id,
            "status": new_status.value,
            "actor_id": actor.id,
        },
    )
    return appointment


# --- listing ---

SortOrder = Literal["start_time", "-start_time"]


def _apply_common_filters(
    query: Query,
    status_filter: AppointmentStatus | None,
    professional_id: int | None,
    date_from: date | None,
    date_to: date | None,
) -> Query:
    if status_filter is not None:
        query = query.filter(Appointment.status == status_filter)
    if professional_id is not None:
        query = query.filter(Appointment.professional_id == professional_id)
    if date_from is not None:
        start_utc, _ = local_day_bounds_utc(date_from)
        query = query.filter(Appointment.start_time >= start_utc)
    if date_to is not None:
        _, end_utc = local_day_bounds_utc(date_to)
        query = query.filter(Appointment.start_time < end_utc)
    return query


def _paginate(query: Query, sort: SortOrder, page: int, page_size: int):
    total = query.count()
    order = Appointment.start_time.desc() if sort == "-start_time" else Appointment.start_time
    items = (
        # Eager-load what the response shows, so a page of 50 rows is
        # 1 query instead of 1 + 50 + 50 lazy loads (the N+1 problem).
        query.options(joinedload(Appointment.service), joinedload(Appointment.professional))
        .order_by(order, Appointment.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return items, total


def list_user_appointments(
    db: Session,
    user_id: int,
    time_filter: Literal["past", "upcoming"] | None = None,
    status_filter: AppointmentStatus | None = None,
    professional_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    sort: SortOrder = "start_time",
    page: int = 1,
    page_size: int = 10,
) -> tuple[list[Appointment], int]:
    query = db.query(Appointment).filter(Appointment.user_id == user_id)

    now = _now()
    if time_filter == "past":
        query = query.filter(Appointment.start_time < now)
    elif time_filter == "upcoming":
        query = query.filter(Appointment.start_time >= now)

    query = _apply_common_filters(query, status_filter, professional_id, date_from, date_to)
    return _paginate(query, sort, page, page_size)


def list_appointments_for_staff(
    db: Session,
    actor: User,
    status_filter: AppointmentStatus | None = None,
    professional_id: int | None = None,
    user_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    sort: SortOrder = "start_time",
    page: int = 1,
    page_size: int = 10,
) -> tuple[list[Appointment], int]:
    """Admins see everything; a professional only sees their own calendar."""
    query = db.query(Appointment)

    if actor.role == UserRole.PROFESSIONAL:
        own = actor.professional
        if own is None:
            return [], 0
        query = query.filter(Appointment.professional_id == own.id)

    if user_id is not None:
        query = query.filter(Appointment.user_id == user_id)
    query = _apply_common_filters(query, status_filter, professional_id, date_from, date_to)
    return _paginate(query, sort, page, page_size)

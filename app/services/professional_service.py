"""Managing professionals and their schedules."""

import logging
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import BUSINESS_TIMEZONE
from app.core.errors import BusinessRuleError, ConflictError, NotFoundError, PermissionDeniedError
from app.models.appointment import ACTIVE_STATUSES, Appointment
from app.models.professional import Break, Professional, TimeOff, WorkingHours
from app.models.service import Service
from app.models.user import User, UserRole
from app.schemas.professional import (
    BreakIn,
    ProfessionalCreate,
    ProfessionalUpdate,
    TimeOffCreate,
    WorkingHoursIn,
)
from app.services.availability_service import local_day_bounds_utc
from app.services.slot_cache import invalidate_professional_slots

logger = logging.getLogger(__name__)


def get_professional(db: Session, professional_id: int) -> Professional:
    professional = (
        db.query(Professional)
        .options(selectinload(Professional.services))
        .filter(Professional.id == professional_id)
        .one_or_none()
    )
    if professional is None:
        raise NotFoundError("Professional not found")
    return professional


def list_professionals(
    db: Session, service_id: int | None = None, include_inactive: bool = False
) -> list[Professional]:
    query = db.query(Professional).options(selectinload(Professional.services))
    if not include_inactive:
        query = query.filter(Professional.is_active.is_(True))
    if service_id is not None:
        query = query.filter(Professional.services.any(Service.id == service_id))
    return query.order_by(Professional.id).all()


def ensure_can_manage(professional: Professional, actor: User) -> None:
    """Admins manage everyone; a professional manages only themselves."""
    if actor.role == UserRole.ADMIN:
        return
    if actor.role == UserRole.PROFESSIONAL and professional.user_id == actor.id:
        return
    raise PermissionDeniedError("You can only manage your own schedule")


def _load_services(db: Session, service_ids: list[int]) -> list[Service]:
    services = db.query(Service).filter(Service.id.in_(service_ids)).all() if service_ids else []
    missing = set(service_ids) - {s.id for s in services}
    if missing:
        raise NotFoundError(f"Service(s) not found: {sorted(missing)}")
    return services


def _link_user(db: Session, professional: Professional, user_id: int | None) -> None:
    if user_id is None:
        professional.user_id = None
        return
    user = db.get(User, user_id)
    if user is None:
        raise NotFoundError("User not found")
    if user.role == UserRole.ADMIN:
        raise BusinessRuleError("An admin account can't also be a professional")
    user.role = UserRole.PROFESSIONAL
    professional.user_id = user.id


def _commit_professional(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError("That user is already linked to another professional") from exc


def create_professional(db: Session, data: ProfessionalCreate) -> Professional:
    professional = Professional(name=data.name, bio=data.bio)
    professional.services = _load_services(db, data.service_ids)
    _link_user(db, professional, data.user_id)
    db.add(professional)
    _commit_professional(db)
    db.refresh(professional)
    logger.info("professional created", extra={"professional_id": professional.id})
    return professional


def update_professional(
    db: Session, professional: Professional, data: ProfessionalUpdate
) -> Professional:
    changes = data.model_dump(exclude_unset=True)
    if "name" in changes:
        professional.name = changes["name"]
    if "bio" in changes:
        professional.bio = changes["bio"]
    if "is_active" in changes:
        professional.is_active = changes["is_active"]
    if "service_ids" in changes:
        professional.services = _load_services(db, changes["service_ids"])
    if "user_id" in changes:
        _link_user(db, professional, changes["user_id"])
    _commit_professional(db)
    db.refresh(professional)
    invalidate_professional_slots(professional.id)
    return professional


def replace_working_hours(
    db: Session, professional: Professional, hours: list[WorkingHoursIn]
) -> list[WorkingHours]:
    """PUT semantics: the list sent becomes the whole weekly schedule.
    Delete + insert in one transaction, so readers never see a half-
    updated week. Existing appointments are left untouched."""
    db.query(WorkingHours).filter(WorkingHours.professional_id == professional.id).delete()
    db.add_all(WorkingHours(professional_id=professional.id, **h.model_dump()) for h in hours)
    db.commit()
    db.expire(professional)
    invalidate_professional_slots(professional.id)
    return professional.working_hours


def replace_breaks(db: Session, professional: Professional, breaks: list[BreakIn]) -> list[Break]:
    db.query(Break).filter(Break.professional_id == professional.id).delete()
    db.add_all(Break(professional_id=professional.id, **b.model_dump()) for b in breaks)
    db.commit()
    db.expire(professional)
    invalidate_professional_slots(professional.id)
    return professional.breaks


def add_time_off(db: Session, professional: Professional, data: TimeOffCreate) -> TimeOff:
    today_local = datetime.now(BUSINESS_TIMEZONE).date()
    if data.date < today_local:
        raise BusinessRuleError("Time off can't be added for a past date")

    # Refuse rather than silently orphan bookings: the professional (or
    # admin) has to cancel/move that day's appointments first.
    day_start, day_end = local_day_bounds_utc(data.date)
    booked = (
        db.query(Appointment.id)
        .filter(
            Appointment.professional_id == professional.id,
            Appointment.status.in_(ACTIVE_STATUSES),
            Appointment.start_time < day_end,
            Appointment.end_time > day_start,
        )
        .count()
    )
    if booked:
        raise ConflictError(
            f"There are {booked} active appointment(s) on that date - "
            "cancel or reschedule them first",
            details={"active_appointments": booked},
        )

    time_off = TimeOff(professional_id=professional.id, date=data.date, reason=data.reason)
    db.add(time_off)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError("Time off already exists for that date") from exc
    db.refresh(time_off)
    invalidate_professional_slots(professional.id)
    return time_off


def remove_time_off(db: Session, professional: Professional, time_off_id: int) -> None:
    time_off = db.get(TimeOff, time_off_id)
    if time_off is None or time_off.professional_id != professional.id:
        raise NotFoundError("Time off not found")
    db.delete(time_off)
    db.commit()
    invalidate_professional_slots(professional.id)

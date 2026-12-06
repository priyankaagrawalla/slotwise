from datetime import date, datetime

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.config import BUSINESS_TIMEZONE
from app.core.deps import get_current_user, require_admin
from app.core.errors import BusinessRuleError, NotFoundError
from app.database.session import get_db
from app.models.service import Service
from app.models.user import User
from app.schemas.appointment import AvailableSlot
from app.schemas.professional import (
    BreakOut,
    BreaksIn,
    ProfessionalCreate,
    ProfessionalOut,
    ProfessionalUpdate,
    ScheduleOut,
    TimeOffCreate,
    TimeOffOut,
    WeeklyHoursIn,
    WorkingHoursOut,
)
from app.services import professional_service
from app.services.slot_cache import get_available_slots

router = APIRouter(prefix="/professionals", tags=["professionals"])


# --- browsing (public) ---


@router.get("", response_model=list[ProfessionalOut])
def list_professionals(
    service_id: int | None = Query(None, description="Only professionals offering this service"),
    db: Session = Depends(get_db),
):
    return professional_service.list_professionals(db, service_id=service_id)


@router.get("/{professional_id}", response_model=ProfessionalOut)
def get_professional(professional_id: int, db: Session = Depends(get_db)):
    return professional_service.get_professional(db, professional_id)


@router.get("/{professional_id}/schedule", response_model=ScheduleOut)
def get_schedule(professional_id: int, db: Session = Depends(get_db)):
    professional = professional_service.get_professional(db, professional_id)
    today = datetime.now(BUSINESS_TIMEZONE).date()
    return ScheduleOut(
        working_hours=professional.working_hours,
        breaks=professional.breaks,
        time_off=[t for t in professional.time_off if t.date >= today],
    )


@router.get("/{professional_id}/available-slots", response_model=list[AvailableSlot])
def available_slots(
    professional_id: int,
    service_id: int,
    slot_date: date = Query(..., alias="date"),
    db: Session = Depends(get_db),
):
    """Free start times for one service on one day. Public, and cached in
    Redis (invalidated whenever the professional's calendar changes)."""
    professional = professional_service.get_professional(db, professional_id)
    service = db.get(Service, service_id)
    if service is None:
        raise NotFoundError("Service not found")

    if slot_date < datetime.now(BUSINESS_TIMEZONE).date():
        raise BusinessRuleError("Cannot list available slots for a past date")
    if not professional.is_active or service not in professional.services:
        return []

    slots = get_available_slots(db, professional, service, slot_date)
    return [AvailableSlot(start_time=start, end_time=end) for start, end in slots]


# --- admin: create / edit professionals ---


@router.post("", response_model=ProfessionalOut, status_code=status.HTTP_201_CREATED)
def create_professional(
    data: ProfessionalCreate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    return professional_service.create_professional(db, data)


@router.patch("/{professional_id}", response_model=ProfessionalOut)
def update_professional(
    professional_id: int,
    data: ProfessionalUpdate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    professional = professional_service.get_professional(db, professional_id)
    return professional_service.update_professional(db, professional, data)


# --- schedule management: admin or the professional themselves ---


def _managed_professional(professional_id: int, db: Session, actor: User):
    professional = professional_service.get_professional(db, professional_id)
    professional_service.ensure_can_manage(professional, actor)
    return professional


@router.put("/{professional_id}/working-hours", response_model=list[WorkingHoursOut])
def set_working_hours(
    professional_id: int,
    data: WeeklyHoursIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Replaces the whole weekly schedule. Weekdays not sent are days off."""
    professional = _managed_professional(professional_id, db, current_user)
    return professional_service.replace_working_hours(db, professional, data.hours)


@router.put("/{professional_id}/breaks", response_model=list[BreakOut])
def set_breaks(
    professional_id: int,
    data: BreaksIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    professional = _managed_professional(professional_id, db, current_user)
    return professional_service.replace_breaks(db, professional, data.breaks)


@router.post(
    "/{professional_id}/time-off", response_model=TimeOffOut, status_code=status.HTTP_201_CREATED
)
def add_time_off(
    professional_id: int,
    data: TimeOffCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    professional = _managed_professional(professional_id, db, current_user)
    return professional_service.add_time_off(db, professional, data)


@router.delete("/{professional_id}/time-off/{time_off_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_time_off(
    professional_id: int,
    time_off_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    professional = _managed_professional(professional_id, db, current_user)
    professional_service.remove_time_off(db, professional, time_off_id)

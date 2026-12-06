from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_user, require_roles
from app.core.errors import NotFoundError
from app.core.rate_limit import limit_by_user
from app.database.session import get_db
from app.models.appointment import AppointmentStatus
from app.models.service import Service
from app.models.user import User, UserRole
from app.schemas.appointment import (
    AppointmentCancel,
    AppointmentCreate,
    AppointmentOut,
    AppointmentReschedule,
    AppointmentStatusUpdate,
)
from app.schemas.common import Page
from app.services.appointment_service import (
    SortOrder,
    cancel_appointment,
    change_status,
    create_appointment,
    get_appointment_for_actor,
    list_appointments_for_staff,
    list_user_appointments,
    reschedule_appointment,
)

router = APIRouter(prefix="/appointments", tags=["appointments"])

# The service layer raises domain errors (app/core/errors.py); the
# handlers in app/main.py turn them into HTTP responses. So the routes
# below only deal with HTTP concerns: parsing input, auth, status codes.


@router.post(
    "",
    response_model=AppointmentOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(limit_by_user("booking", "rate_limit_booking_per_minute"))],
    responses={200: {"description": "Replay of an earlier request with the same Idempotency-Key"}},
)
def book_appointment(
    appointment_in: AppointmentCreate,
    response: Response,
    idempotency_key: str | None = Header(
        None,
        alias="Idempotency-Key",
        max_length=255,
        description="Any unique string (e.g. a UUID). Retrying with the same key "
        "returns the original appointment instead of booking twice.",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    service = db.get(Service, appointment_in.service_id)
    if service is None:
        raise NotFoundError("Service not found")

    appointment, replayed = create_appointment(
        db=db,
        user=current_user,
        service=service,
        professional_id=appointment_in.professional_id,
        start_time=appointment_in.start_time,
        idempotency_key=idempotency_key,
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
        response.headers["Idempotent-Replayed"] = "true"
    return appointment


# IMPORTANT: this must be defined before any "/{appointment_id}" style
# route below it - otherwise FastAPI would try to parse "me" as an id.
@router.get("/me", response_model=Page[AppointmentOut])
def list_my_appointments(
    time_filter: Literal["past", "upcoming"] | None = None,
    status_filter: AppointmentStatus | None = Query(None, alias="status"),
    professional_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    sort: SortOrder = "start_time",
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Your booking history. `sort=-start_time` for newest first."""
    items, total = list_user_appointments(
        db,
        current_user.id,
        time_filter=time_filter,
        status_filter=status_filter,
        professional_id=professional_id,
        date_from=date_from,
        date_to=date_to,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    return Page(items=items, total=total, page=page, page_size=page_size)


@router.get("", response_model=Page[AppointmentOut])
def list_appointments(
    status_filter: AppointmentStatus | None = Query(None, alias="status"),
    professional_id: int | None = None,
    user_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    sort: SortOrder = "start_time",
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.ADMIN, UserRole.PROFESSIONAL)),
):
    """Admins see every appointment; professionals see their own calendar."""
    items, total = list_appointments_for_staff(
        db,
        actor,
        status_filter=status_filter,
        professional_id=professional_id,
        user_id=user_id,
        date_from=date_from,
        date_to=date_to,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    return Page(items=items, total=total, page=page, page_size=page_size)


@router.get("/{appointment_id}", response_model=AppointmentOut)
def get_appointment(
    appointment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return get_appointment_for_actor(db, appointment_id, current_user)


@router.post("/{appointment_id}/cancel", response_model=AppointmentOut)
def cancel(
    appointment_id: int,
    cancel_in: AppointmentCancel | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    appointment = get_appointment_for_actor(db, appointment_id, current_user, for_update=True)
    reason = cancel_in.reason if cancel_in else None
    return cancel_appointment(db, appointment, current_user, reason)


@router.patch("/{appointment_id}/reschedule", response_model=AppointmentOut)
def reschedule(
    appointment_id: int,
    reschedule_in: AppointmentReschedule,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    appointment = get_appointment_for_actor(db, appointment_id, current_user, for_update=True)
    return reschedule_appointment(db, appointment, current_user, reschedule_in.start_time)


@router.patch("/{appointment_id}/status", response_model=AppointmentOut)
def update_status(
    appointment_id: int,
    status_in: AppointmentStatusUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Confirm, complete or mark no-show. Assigned professional or admin only."""
    appointment = get_appointment_for_actor(db, appointment_id, current_user, for_update=True)
    return change_status(db, appointment, current_user, status_in.status)

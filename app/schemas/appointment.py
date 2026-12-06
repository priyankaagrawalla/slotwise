from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.appointment import AppointmentStatus


# Shared by "create" and "reschedule": the client must send a timezone-aware
# timestamp (e.g. "2026-07-21T10:00:00+03:00" or "...Z" for UTC). We reject
# naive datetimes here so an ambiguous time never reaches the DB layer.
class _TimezoneAwareStartTime(BaseModel):
    start_time: datetime

    @field_validator("start_time")
    @classmethod
    def start_time_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError(
                "start_time must include timezone info, e.g. '2026-07-21T10:00:00+03:00'"
            )
        return value


class AppointmentCreate(_TimezoneAwareStartTime):
    service_id: int
    professional_id: int


class AppointmentReschedule(_TimezoneAwareStartTime):
    pass


class AppointmentCancel(BaseModel):
    reason: str | None = Field(None, max_length=500)


class AppointmentStatusUpdate(BaseModel):
    # Cancelling has its own endpoint (it has the cutoff rule); "scheduled"
    # is only ever set by booking/rescheduling.
    status: Literal[
        AppointmentStatus.CONFIRMED, AppointmentStatus.COMPLETED, AppointmentStatus.NO_SHOW
    ]


class ServiceSummary(BaseModel):
    id: int
    name: str
    duration_minutes: int
    model_config = ConfigDict(from_attributes=True)


class ProfessionalSummary(BaseModel):
    id: int
    name: str
    model_config = ConfigDict(from_attributes=True)


class AppointmentOut(BaseModel):
    id: int
    user_id: int
    service_id: int
    professional_id: int
    start_time: datetime
    end_time: datetime
    status: AppointmentStatus
    cancelled_at: datetime | None
    cancellation_reason: str | None
    created_at: datetime
    service: ServiceSummary
    professional: ProfessionalSummary

    model_config = ConfigDict(from_attributes=True)


class AvailableSlot(BaseModel):
    start_time: datetime
    end_time: datetime

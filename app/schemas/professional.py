from datetime import date, time

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.service import ServiceOut

# --- professionals ---


class ProfessionalCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    bio: str | None = Field(None, max_length=2000)
    # Optional login account; that user gets the "professional" role.
    user_id: int | None = None
    service_ids: list[int] = Field(default_factory=list)


class ProfessionalUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    bio: str | None = Field(None, max_length=2000)
    is_active: bool | None = None
    user_id: int | None = None
    service_ids: list[int] | None = None


class ProfessionalOut(BaseModel):
    id: int
    name: str
    bio: str | None
    is_active: bool
    user_id: int | None
    services: list[ServiceOut]

    model_config = ConfigDict(from_attributes=True)


# --- schedule ---


class _TimeRange(BaseModel):
    weekday: int = Field(..., ge=0, le=6, description="0 = Monday ... 6 = Sunday")
    start_time: time
    end_time: time

    @model_validator(mode="after")
    def end_after_start(self):
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be after start_time")
        return self


class WorkingHoursIn(_TimeRange):
    pass


class BreakIn(_TimeRange):
    pass


class WorkingHoursOut(_TimeRange):
    model_config = ConfigDict(from_attributes=True)


class BreakOut(_TimeRange):
    id: int
    model_config = ConfigDict(from_attributes=True)


class WeeklyHoursIn(BaseModel):
    """The full weekly schedule. Weekdays left out are days off."""

    hours: list[WorkingHoursIn] = Field(..., max_length=7)

    @model_validator(mode="after")
    def one_window_per_weekday(self):
        weekdays = [h.weekday for h in self.hours]
        if len(weekdays) != len(set(weekdays)):
            raise ValueError("Each weekday can appear at most once")
        return self


class BreaksIn(BaseModel):
    breaks: list[BreakIn] = Field(..., max_length=50)

    @model_validator(mode="after")
    def no_overlapping_breaks(self):
        by_day: dict[int, list[BreakIn]] = {}
        for b in self.breaks:
            by_day.setdefault(b.weekday, []).append(b)
        for day_breaks in by_day.values():
            day_breaks.sort(key=lambda b: b.start_time)
            for prev, nxt in zip(day_breaks, day_breaks[1:]):
                if nxt.start_time < prev.end_time:
                    raise ValueError("Breaks on the same weekday must not overlap")
        return self


class TimeOffCreate(BaseModel):
    date: date
    reason: str | None = Field(None, max_length=200)


class TimeOffOut(TimeOffCreate):
    id: int
    model_config = ConfigDict(from_attributes=True)


class ScheduleOut(BaseModel):
    working_hours: list[WorkingHoursOut]
    breaks: list[BreakOut]
    time_off: list[TimeOffOut]

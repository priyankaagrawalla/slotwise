import enum

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import relationship

from app.database.base import Base


class AppointmentStatus(str, enum.Enum):
    SCHEDULED = "scheduled"  # booked, waiting for the professional to confirm
    CONFIRMED = "confirmed"  # professional accepted it
    COMPLETED = "completed"  # it happened
    CANCELLED = "cancelled"  # cancelled by the customer or staff
    NO_SHOW = "no_show"  # customer didn't turn up


# Statuses that occupy a time slot. Everything else frees it.
ACTIVE_STATUSES = (AppointmentStatus.SCHEDULED, AppointmentStatus.CONFIRMED)


class Appointment(Base):
    __tablename__ = "appointments"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    service_id = Column(Integer, ForeignKey("services.id"), nullable=False)
    professional_id = Column(Integer, ForeignKey("professionals.id"), nullable=False)

    # timezone=True -> Postgres stores these as TIMESTAMPTZ (always UTC
    # internally). We always work with UTC datetimes in the app code.
    start_time = Column(DateTime(timezone=True), nullable=False)
    end_time = Column(DateTime(timezone=True), nullable=False)

    status = Column(
        Enum(AppointmentStatus), nullable=False, default=AppointmentStatus.SCHEDULED
    )
    cancelled_at = Column(DateTime(timezone=True), nullable=True)
    cancellation_reason = Column(String(500), nullable=True)
    # Set by the reminder worker, so each appointment is reminded once.
    reminder_sent_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    user = relationship("User", back_populates="appointments")
    service = relationship("Service", back_populates="appointments")
    professional = relationship("Professional", back_populates="appointments")

    __table_args__ = (
        CheckConstraint("end_time > start_time", name="ck_appointments_time_range"),
        # The real guarantee against double booking. The service layer
        # checks for overlaps too (to give a friendly error), but two
        # requests racing each other could both pass that check. This
        # constraint makes Postgres itself refuse the second insert:
        # no two *active* appointments of the same professional may have
        # overlapping [start, end) ranges. Needs the btree_gist extension
        # for the "professional_id WITH =" part.
        ExcludeConstraint(
            (professional_id, "="),
            (func.tstzrange(start_time, end_time, "[)"), "&&"),
            name="ex_appointments_no_overlap",
            using="gist",
            where=text("status IN ('SCHEDULED', 'CONFIRMED')"),
        ),
        # "My appointments" and "a professional's day" are the two hot
        # queries - both filter on an owner and range over start_time.
        Index("ix_appointments_user_start", "user_id", "start_time"),
        Index("ix_appointments_professional_start", "professional_id", "start_time"),
        # Reminder worker: active appointments not yet reminded, by time.
        Index(
            "ix_appointments_reminder_due",
            "start_time",
            postgresql_where=text(
                "reminder_sent_at IS NULL AND status IN ('SCHEDULED', 'CONFIRMED')"
            ),
        ),
    )

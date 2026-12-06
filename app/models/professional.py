"""Professionals and their availability.

A professional is the person an appointment is booked with. Availability
is described by three things, all in the business's local timezone:

- WorkingHours: one opening window per weekday (no row = closed that day)
- Break: recurring weekly gaps inside the working hours (e.g. lunch)
- TimeOff: specific dates the professional is unavailable (holidays)
"""

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Table,
    Text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import relationship

from app.database.base import Base

# Which professional offers which service (many-to-many).
professional_services = Table(
    "professional_services",
    Base.metadata,
    Column(
        "professional_id",
        Integer,
        ForeignKey("professionals.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "service_id",
        Integer,
        ForeignKey("services.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class Professional(Base):
    __tablename__ = "professionals"

    id = Column(Integer, primary_key=True)
    # Optional login account, so the professional can manage their own
    # schedule and appointments. unique -> one account per professional.
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), unique=True, nullable=True
    )
    name = Column(String(100), nullable=False)
    bio = Column(Text, nullable=True)
    # Deactivated professionals keep their history but can't be booked.
    is_active = Column(Boolean, nullable=False, default=True, server_default="true")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    user = relationship("User", back_populates="professional")
    services = relationship(
        "Service", secondary=professional_services, back_populates="professionals"
    )
    working_hours = relationship(
        "WorkingHours",
        back_populates="professional",
        cascade="all, delete-orphan",
        order_by="WorkingHours.weekday",
    )
    breaks = relationship(
        "Break",
        back_populates="professional",
        cascade="all, delete-orphan",
        order_by="(Break.weekday, Break.start_time)",
    )
    time_off = relationship(
        "TimeOff",
        back_populates="professional",
        cascade="all, delete-orphan",
        order_by="TimeOff.date",
    )
    appointments = relationship("Appointment", back_populates="professional")


class WorkingHours(Base):
    __tablename__ = "working_hours"
    __table_args__ = (
        UniqueConstraint("professional_id", "weekday", name="uq_working_hours_professional_weekday"),
        CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_working_hours_weekday"),
        CheckConstraint("end_time > start_time", name="ck_working_hours_range"),
    )

    id = Column(Integer, primary_key=True)
    professional_id = Column(
        Integer, ForeignKey("professionals.id", ondelete="CASCADE"), nullable=False
    )
    weekday = Column(SmallInteger, nullable=False)  # 0 = Monday ... 6 = Sunday
    start_time = Column(Time, nullable=False)
    end_time = Column(Time, nullable=False)

    professional = relationship("Professional", back_populates="working_hours")


class Break(Base):
    __tablename__ = "breaks"
    __table_args__ = (
        CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_breaks_weekday"),
        CheckConstraint("end_time > start_time", name="ck_breaks_range"),
    )

    id = Column(Integer, primary_key=True)
    professional_id = Column(
        Integer, ForeignKey("professionals.id", ondelete="CASCADE"), nullable=False, index=True
    )
    weekday = Column(SmallInteger, nullable=False)
    start_time = Column(Time, nullable=False)
    end_time = Column(Time, nullable=False)

    professional = relationship("Professional", back_populates="breaks")


class TimeOff(Base):
    __tablename__ = "time_off"
    __table_args__ = (
        UniqueConstraint("professional_id", "date", name="uq_time_off_professional_date"),
    )

    id = Column(Integer, primary_key=True)
    professional_id = Column(
        Integer, ForeignKey("professionals.id", ondelete="CASCADE"), nullable=False
    )
    date = Column(Date, nullable=False)
    reason = Column(String(200), nullable=True)

    professional = relationship("Professional", back_populates="time_off")

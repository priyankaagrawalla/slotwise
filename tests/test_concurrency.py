"""Real concurrent bookings.

Every other test runs inside one rolled-back transaction, which can't
show a race - there is only one connection. These tests use separate
connections that really commit, so two bookings genuinely compete.
They clean up after themselves by truncating the tables.
"""

import threading
from datetime import time

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppointmentOverlapError
from app.models import Appointment, Professional, Service, User, WorkingHours
from app.models.appointment import AppointmentStatus
from app.services.appointment_service import create_appointment
from tests.utils import at


@pytest.fixture
def committed_world(engine):
    """A professional, a service and two customers, committed for real."""
    with Session(engine) as db:
        service = Service(name="Hair Cut", duration_minutes=30)
        professional = Professional(name="Alex", services=[service])
        professional.working_hours = [
            WorkingHours(weekday=d, start_time=time(9), end_time=time(18)) for d in range(7)
        ]
        users = [User(email=f"racer{i}@example.com", hashed_password="x") for i in range(2)]
        db.add_all([professional, *users])
        db.commit()
        ids = {
            "service": service.id,
            "professional": professional.id,
            "users": [u.id for u in users],
        }
    yield ids
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE idempotency_keys, appointments, working_hours, breaks, time_off, "
                "professional_services, professionals, services, users RESTART IDENTITY CASCADE"
            )
        )


def test_two_simultaneous_bookings_for_the_same_slot(engine, committed_world):
    """Both threads start together and ask for the same slot. Exactly one
    must win; the other must get the normal overlap error (not a 500 and
    not a second appointment)."""
    barrier = threading.Barrier(2)
    results: list[str] = []

    def attempt(user_id: int) -> None:
        with Session(engine) as db:
            user = db.get(User, user_id)
            service = db.get(Service, committed_world["service"])
            barrier.wait()
            try:
                create_appointment(db, user, service, committed_world["professional"], at(10, 0))
                results.append("booked")
            except AppointmentOverlapError:
                results.append("conflict")

    threads = [threading.Thread(target=attempt, args=(uid,)) for uid in committed_world["users"]]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert sorted(results) == ["booked", "conflict"]
    with Session(engine) as db:
        assert db.query(Appointment).count() == 1


def test_same_idempotency_key_sent_twice_at_once(engine, committed_world):
    """A client retrying before the first response arrived: both requests
    must resolve to the same single appointment."""
    barrier = threading.Barrier(2)
    ids: list[int] = []
    user_id = committed_world["users"][0]

    def attempt() -> None:
        with Session(engine) as db:
            user = db.get(User, user_id)
            service = db.get(Service, committed_world["service"])
            barrier.wait()
            appointment, _ = create_appointment(
                db, user, service, committed_world["professional"], at(11, 0), "retry-key"
            )
            ids.append(appointment.id)

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert len(ids) == 2 and ids[0] == ids[1]


def test_exclusion_constraint_blocks_overlaps_written_directly(engine, committed_world):
    """Even code that bypasses the service layer entirely can't create a
    double booking - Postgres refuses it."""
    user_id = committed_world["users"][0]
    with Session(engine) as db:
        common = dict(
            user_id=user_id,
            service_id=committed_world["service"],
            professional_id=committed_world["professional"],
            status=AppointmentStatus.SCHEDULED,
        )
        db.add(Appointment(start_time=at(10, 0), end_time=at(10, 30), **common))
        db.commit()

        db.add(Appointment(start_time=at(10, 15), end_time=at(10, 45), **common))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # ...but a cancelled row in the same range is fine
        db.add(
            Appointment(
                start_time=at(10, 15),
                end_time=at(10, 45),
                **{**common, "status": AppointmentStatus.CANCELLED},
            )
        )
        db.commit()

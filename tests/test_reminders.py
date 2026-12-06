"""The reminder worker, tested by calling one batch directly (the loop
around it is just sleep + retry)."""

import logging
from datetime import datetime, timedelta, timezone

from app.models.appointment import AppointmentStatus
from app.services.reminder_service import send_due_reminders


def in_hours(hours: float) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def test_due_appointments_get_one_reminder(db_session, appointment_factory, caplog):
    appointment = appointment_factory(in_hours(3))

    with caplog.at_level(logging.INFO, logger="slotwise.notifications"):
        assert send_due_reminders(db_session) == 1

    db_session.refresh(appointment)
    assert appointment.reminder_sent_at is not None
    record = next(r for r in caplog.records if r.message == "appointment reminder")
    assert record.appointment_id == appointment.id
    assert record.recipient == "user@example.com"

    # Second run: already reminded, nothing to do
    assert send_due_reminders(db_session) == 0


def test_appointments_beyond_the_lead_time_wait(db_session, appointment_factory):
    appointment_factory(in_hours(48))
    assert send_due_reminders(db_session) == 0


def test_past_appointments_are_not_reminded(db_session, appointment_factory):
    appointment_factory(in_hours(-1))
    assert send_due_reminders(db_session) == 0


def test_cancelled_appointments_are_not_reminded(db_session, appointment_factory):
    appointment_factory(in_hours(3), status=AppointmentStatus.CANCELLED)
    assert send_due_reminders(db_session) == 0


def test_confirmed_appointments_are_reminded(db_session, appointment_factory):
    appointment_factory(in_hours(3), status=AppointmentStatus.CONFIRMED)
    assert send_due_reminders(db_session) == 1

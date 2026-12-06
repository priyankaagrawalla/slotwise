"""Appointment reminders.

A small loop inside the API process (started in app/main.py) calls
send_due_reminders() every REMINDER_INTERVAL_SECONDS. No Celery, no
message broker: the database row *is* the job.

Safe with several API workers running the loop at once:
SELECT ... FOR UPDATE SKIP LOCKED means each worker grabs a different set
of due appointments, and rows another worker is busy with are skipped
rather than waited on. reminder_sent_at is set in the same transaction,
so an appointment is never reminded twice.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.database.session import SessionLocal
from app.models.appointment import ACTIVE_STATUSES, Appointment
from app.services.notifications import send_appointment_reminder

logger = logging.getLogger(__name__)

BATCH_SIZE = 100


def send_due_reminders(db: Session, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    due_before = now + timedelta(hours=settings.reminder_lead_hours)

    due = (
        db.query(Appointment)
        .options(
            selectinload(Appointment.user),
            selectinload(Appointment.service),
            selectinload(Appointment.professional),
        )
        .filter(
            Appointment.status.in_(ACTIVE_STATUSES),
            Appointment.reminder_sent_at.is_(None),
            Appointment.start_time > now,
            Appointment.start_time <= due_before,
        )
        .order_by(Appointment.start_time)
        .limit(BATCH_SIZE)
        .with_for_update(skip_locked=True, of=Appointment)
        .all()
    )

    for appointment in due:
        send_appointment_reminder(appointment)
        appointment.reminder_sent_at = now

    db.commit()
    if due:
        logger.info("reminders sent", extra={"count": len(due)})
    return len(due)


def _run_once() -> None:
    with SessionLocal() as db:
        send_due_reminders(db)


async def reminder_loop() -> None:
    logger.info(
        "reminder worker started", extra={"interval_seconds": settings.reminder_interval_seconds}
    )
    while True:
        try:
            # The DB driver is synchronous - run it in a thread so the event
            # loop keeps serving requests meanwhile.
            await asyncio.to_thread(_run_once)
        except Exception:
            logger.exception("reminder batch failed")
        await asyncio.sleep(settings.reminder_interval_seconds)

"""Where notifications go.

For this project a "notification" is a structured log line - a real
deployment would swap this function for an email/SMS provider call. It's
kept behind one function so that swap touches nothing else.
"""

import logging

from app.core.config import BUSINESS_TIMEZONE
from app.models.appointment import Appointment

logger = logging.getLogger("slotwise.notifications")


def send_appointment_reminder(appointment: Appointment) -> None:
    local_start = appointment.start_time.astimezone(BUSINESS_TIMEZONE)
    logger.info(
        "appointment reminder",
        extra={
            "event": "appointment_reminder",
            "appointment_id": appointment.id,
            "recipient": appointment.user.email,
            "professional": appointment.professional.name,
            "service": appointment.service.name,
            "starts_at_local": local_start.isoformat(),
        },
    )

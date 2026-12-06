"""Booking, cancelling, rescheduling and status changes over HTTP.

test_overlap.py already pins down the interval logic itself. What matters
here is the translation layer: does each service-level error come back as
the right status code and error code, and does the endpoint behave end to
end.
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.core.config import settings
from app.models.appointment import Appointment, AppointmentStatus
from app.models.idempotency import IdempotencyKey
from tests.utils import at, book, iso, parse, past_at

# --- booking ---


def test_booking_returns_the_created_appointment(user_client, service, professional, user):
    start = at(10, 0)
    response = book(user_client, service, professional, start)

    assert response.status_code == 201
    body = response.json()
    assert body["user_id"] == user.id
    assert body["professional_id"] == professional.id
    assert body["status"] == AppointmentStatus.SCHEDULED.value
    # Nested summaries, so a client doesn't need extra calls to render it
    assert body["service"]["name"] == service.name
    assert body["professional"]["name"] == professional.name
    # end_time is derived from the service duration, never sent by the client
    assert parse(body["end_time"]) == start + timedelta(minutes=service.duration_minutes)


def test_booking_over_an_existing_appointment_conflicts(
    user_client, service, professional, appointment_factory
):
    appointment_factory(at(10, 0))
    response = book(user_client, service, professional, at(10, 15))
    assert response.status_code == 409
    assert response.json()["code"] == "APPOINTMENT_OVERLAP"


def test_booking_back_to_back_is_allowed(user_client, service, professional, appointment_factory):
    appointment_factory(at(10, 0))
    assert book(user_client, service, professional, at(10, 30)).status_code == 201


def test_booking_over_another_users_appointment_conflicts(
    user_client, service, professional, appointment_factory, other_user
):
    """Same professional: the slot is taken regardless of who took it."""
    appointment_factory(at(10, 0), owner=other_user)
    assert book(user_client, service, professional, at(10, 0)).status_code == 409


def test_the_same_time_with_another_professional_is_allowed(
    user_client, service, professional, professional_factory, appointment_factory
):
    appointment_factory(at(10, 0))
    second = professional_factory(name="Sam")
    assert book(user_client, service, second, at(10, 0)).status_code == 201


def test_booking_in_the_past_is_rejected(user_client, service, professional):
    response = book(user_client, service, professional, past_at(10))
    assert response.status_code == 400
    assert response.json()["code"] == "APPOINTMENT_IN_PAST"


def test_booking_outside_working_hours_is_rejected(user_client, service, professional):
    response = book(user_client, service, professional, at(8, 0))
    assert response.status_code == 400
    assert response.json()["code"] == "OUTSIDE_WORKING_HOURS"


def test_booking_that_runs_past_closing_is_rejected(user_client, service, professional):
    assert book(user_client, service, professional, at(17, 45)).status_code == 400


def test_booking_on_a_day_off_is_rejected(user_client, service, professional, admin_client):
    day = at(10, 0).date()
    admin_client.post(f"/professionals/{professional.id}/time-off", json={"date": day.isoformat()})

    response = book(user_client, service, professional, at(10, 0))
    assert response.status_code == 400
    assert response.json()["code"] == "PROFESSIONAL_UNAVAILABLE"


def test_booking_during_a_break_is_rejected(user_client, service, professional, admin_client):
    weekday = at(10, 0).weekday()
    admin_client.put(
        f"/professionals/{professional.id}/breaks",
        json={"breaks": [{"weekday": weekday, "start_time": "12:00", "end_time": "13:00"}]},
    )
    assert book(user_client, service, professional, at(12, 15)).status_code == 400
    assert book(user_client, service, professional, at(13, 0)).status_code == 201


def test_booking_a_service_the_professional_does_not_offer_is_rejected(
    user_client, service_factory, professional
):
    other_service = service_factory(name="Massage")
    response = book(user_client, other_service, professional, at(10, 0))
    assert response.status_code == 400
    assert response.json()["code"] == "SERVICE_NOT_OFFERED"


def test_booking_an_inactive_professional_is_not_found(
    user_client, service, professional, db_session
):
    professional.is_active = False
    db_session.commit()
    assert book(user_client, service, professional, at(10, 0)).status_code == 404


def test_booking_rejects_a_naive_datetime(user_client, service, professional):
    """Without an offset the instant is ambiguous, so the schema refuses
    it before any of the business rules even run."""
    response = user_client.post(
        "/appointments",
        json={
            "service_id": service.id,
            "professional_id": professional.id,
            "start_time": at(10, 0).replace(tzinfo=None).isoformat(),
        },
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["errors"][0]["field"] == "body.start_time"


def test_booking_an_unknown_service_is_not_found(user_client, service, professional):
    response = user_client.post(
        "/appointments",
        json={
            "service_id": service.id + 999,
            "professional_id": professional.id,
            "start_time": iso(at(10, 0)),
        },
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "Service not found", "code": "NOT_FOUND"}


def test_booking_an_unknown_professional_is_not_found(user_client, service, professional):
    response = user_client.post(
        "/appointments",
        json={
            "service_id": service.id,
            "professional_id": professional.id + 999,
            "start_time": iso(at(10, 0)),
        },
    )
    assert response.status_code == 404


def test_booking_requires_authentication(client, service, professional):
    response = book(client, service, professional, at(10, 0))
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"


def test_the_database_rejects_an_overlap_the_service_layer_missed(
    user_client, service, professional, appointment_factory, monkeypatch
):
    """Simulates losing a race: the friendly overlap check is switched off,
    so only the Postgres exclusion constraint stands in the way. The
    caller must still get a clean 409, not a 500."""
    appointment_factory(at(10, 0))
    monkeypatch.setattr(
        "app.services.appointment_service.has_overlap", lambda *args, **kwargs: False
    )
    response = book(user_client, service, professional, at(10, 15))
    assert response.status_code == 409
    assert response.json()["code"] == "APPOINTMENT_OVERLAP"


# --- idempotency ---


def test_retrying_with_the_same_key_returns_the_original(
    user_client, service, professional, db_session
):
    first = book(user_client, service, professional, at(10, 0), **{"Idempotency-Key": "abc-123"})
    retry = book(user_client, service, professional, at(10, 0), **{"Idempotency-Key": "abc-123"})

    assert first.status_code == 201
    # 200, not 409: from the client's point of view the booking succeeded
    assert retry.status_code == 200
    assert retry.headers["Idempotent-Replayed"] == "true"
    assert retry.json()["id"] == first.json()["id"]
    assert db_session.query(Appointment).count() == 1


def test_reusing_a_key_for_a_different_booking_is_rejected(user_client, service, professional):
    book(user_client, service, professional, at(10, 0), **{"Idempotency-Key": "abc-123"})
    response = book(user_client, service, professional, at(14, 0), **{"Idempotency-Key": "abc-123"})

    assert response.status_code == 422
    assert response.json()["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_keys_are_scoped_per_user(user_client, other_user_client, service, professional):
    """Two clients happening to pick the same key must not see each
    other's bookings."""
    book(user_client, service, professional, at(10, 0), **{"Idempotency-Key": "same"})
    response = book(other_user_client, service, professional, at(14, 0), **{"Idempotency-Key": "same"})
    assert response.status_code == 201


def test_a_failed_booking_does_not_store_its_key(
    user_client, service, professional, appointment_factory, db_session
):
    """Key and appointment are written in one transaction - a refused
    booking leaves no key behind, so the client can fix and retry."""
    appointment_factory(at(10, 0))
    book(user_client, service, professional, at(10, 0), **{"Idempotency-Key": "k1"})
    assert db_session.query(IdempotencyKey).count() == 0

    assert book(
        user_client, service, professional, at(14, 0), **{"Idempotency-Key": "k1"}
    ).status_code == 201


def test_without_a_key_a_retry_is_just_another_booking_attempt(user_client, service, professional):
    book(user_client, service, professional, at(10, 0))
    assert book(user_client, service, professional, at(10, 0)).status_code == 409


# --- cancel ---


def test_cancelling_sets_the_status_without_deleting(
    user_client, appointment_factory, db_session
):
    appointment = appointment_factory(at(10, 0))
    response = user_client.post(
        f"/appointments/{appointment.id}/cancel", json={"reason": "Can't make it"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == AppointmentStatus.CANCELLED.value
    assert body["cancellation_reason"] == "Can't make it"
    assert body["cancelled_at"] is not None
    # Soft delete: the row is still there
    db_session.refresh(appointment)
    assert appointment.status == AppointmentStatus.CANCELLED


def test_cancelling_without_a_body_works(user_client, appointment_factory):
    appointment = appointment_factory(at(10, 0))
    assert user_client.post(f"/appointments/{appointment.id}/cancel").status_code == 200


def test_cancelling_frees_the_slot_for_someone_else(
    user_client, service, professional, appointment_factory
):
    appointment = appointment_factory(at(10, 0))
    assert book(user_client, service, professional, at(10, 0)).status_code == 409

    user_client.post(f"/appointments/{appointment.id}/cancel")
    assert book(user_client, service, professional, at(10, 0)).status_code == 201


@pytest.mark.parametrize(
    "status",
    [AppointmentStatus.CANCELLED, AppointmentStatus.COMPLETED, AppointmentStatus.NO_SHOW],
)
def test_cancelling_a_finished_appointment_is_an_invalid_transition(
    user_client, appointment_factory, status
):
    appointment = appointment_factory(at(10, 0), status=status)
    response = user_client.post(f"/appointments/{appointment.id}/cancel")
    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATUS_TRANSITION"


def test_cancelling_a_confirmed_appointment_is_allowed(user_client, appointment_factory):
    appointment = appointment_factory(at(10, 0), status=AppointmentStatus.CONFIRMED)
    assert user_client.post(f"/appointments/{appointment.id}/cancel").status_code == 200


def test_customer_cannot_cancel_inside_the_cutoff(user_client, appointment_factory):
    soon = datetime.now(timezone.utc) + timedelta(hours=settings.cancellation_cutoff_hours) / 2
    appointment = appointment_factory(soon)
    response = user_client.post(f"/appointments/{appointment.id}/cancel")
    assert response.status_code == 400
    assert response.json()["code"] == "CANCELLATION_CUTOFF"


def test_staff_can_cancel_inside_the_cutoff(pro_client, admin_client, appointment_factory):
    soon = datetime.now(timezone.utc) + timedelta(minutes=30)
    first = appointment_factory(soon)
    second = appointment_factory(soon + timedelta(hours=1))
    assert pro_client.post(f"/appointments/{first.id}/cancel").status_code == 200
    assert admin_client.post(f"/appointments/{second.id}/cancel").status_code == 200


def test_nobody_can_cancel_an_appointment_that_already_started(
    admin_client, appointment_factory
):
    appointment = appointment_factory(past_at(10))
    response = admin_client.post(f"/appointments/{appointment.id}/cancel")
    assert response.status_code == 400
    assert response.json()["code"] == "APPOINTMENT_ALREADY_STARTED"


def test_cancelling_an_unknown_appointment_is_not_found(user_client):
    assert user_client.post("/appointments/99999/cancel").status_code == 404


# --- reschedule ---


def reschedule(client, appointment_id, start_time):
    return client.patch(
        f"/appointments/{appointment_id}/reschedule", json={"start_time": iso(start_time)}
    )


def test_rescheduling_moves_the_appointment(user_client, appointment_factory):
    appointment = appointment_factory(at(10, 0))
    response = reschedule(user_client, appointment.id, at(14, 0))

    assert response.status_code == 200
    body = response.json()
    assert parse(body["start_time"]) == at(14, 0)
    assert parse(body["end_time"]) == at(14, 30)


def test_rescheduling_a_confirmed_appointment_needs_reconfirming(
    user_client, appointment_factory, db_session
):
    appointment = appointment_factory(at(10, 0), status=AppointmentStatus.CONFIRMED)
    appointment.reminder_sent_at = datetime.now(timezone.utc)
    db_session.commit()

    response = reschedule(user_client, appointment.id, at(14, 0))
    assert response.json()["status"] == AppointmentStatus.SCHEDULED.value
    db_session.refresh(appointment)
    assert appointment.reminder_sent_at is None  # new time -> new reminder


def test_rescheduling_onto_its_own_old_slot_is_allowed(user_client, appointment_factory):
    """Overlapping yourself is not a conflict - a 10 minute nudge keeps
    most of the old range, and must still go through."""
    appointment = appointment_factory(at(10, 0))
    assert reschedule(user_client, appointment.id, at(10, 10)).status_code == 200


def test_rescheduling_onto_another_appointment_conflicts(user_client, appointment_factory):
    appointment = appointment_factory(at(10, 0))
    appointment_factory(at(12, 0))
    assert reschedule(user_client, appointment.id, at(12, 15)).status_code == 409


def test_rescheduling_keeps_the_originally_booked_duration(
    user_client, service, appointment_factory, db_session
):
    """The customer agreed to a 30 minute slot. If the service is later
    redefined as 60 minutes, their existing booking must not silently
    grow."""
    appointment = appointment_factory(at(10, 0))

    service.duration_minutes = 60
    db_session.commit()

    response = reschedule(user_client, appointment.id, at(14, 0))
    assert response.status_code == 200
    assert parse(response.json()["end_time"]) == at(14, 30)


def test_rescheduling_into_the_past_is_rejected(user_client, appointment_factory):
    appointment = appointment_factory(at(10, 0))
    assert reschedule(user_client, appointment.id, past_at(10)).status_code == 400


def test_rescheduling_outside_working_hours_is_rejected(user_client, appointment_factory):
    appointment = appointment_factory(at(10, 0))
    assert reschedule(user_client, appointment.id, at(8, 0)).status_code == 400


def test_rescheduling_a_cancelled_appointment_is_rejected(user_client, appointment_factory):
    appointment = appointment_factory(at(10, 0), status=AppointmentStatus.CANCELLED)
    response = reschedule(user_client, appointment.id, at(14, 0))
    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATUS_TRANSITION"


def test_customer_cannot_reschedule_inside_the_cutoff(user_client, appointment_factory):
    soon = datetime.now(timezone.utc) + timedelta(minutes=30)
    appointment = appointment_factory(soon)
    response = reschedule(user_client, appointment.id, at(14, 0))
    assert response.status_code == 400
    assert response.json()["code"] == "CANCELLATION_CUTOFF"


# --- status transitions (staff) ---


def set_status(client, appointment_id, status):
    return client.patch(f"/appointments/{appointment_id}/status", json={"status": status})


def test_professional_can_confirm(pro_client, appointment_factory):
    appointment = appointment_factory(at(10, 0))
    response = set_status(pro_client, appointment.id, "confirmed")
    assert response.status_code == 200
    assert response.json()["status"] == "confirmed"


def test_customer_cannot_confirm_their_own_booking(user_client, appointment_factory):
    appointment = appointment_factory(at(10, 0))
    response = set_status(user_client, appointment.id, "confirmed")
    assert response.status_code == 403


def test_a_professional_cannot_touch_another_professionals_booking(
    pro_client, appointment_factory, professional_factory
):
    other = professional_factory(name="Sam")
    appointment = appointment_factory(at(10, 0), with_professional=other)
    assert set_status(pro_client, appointment.id, "confirmed").status_code == 403


def test_completing_a_past_confirmed_appointment(pro_client, appointment_factory):
    appointment = appointment_factory(past_at(10), status=AppointmentStatus.CONFIRMED)
    response = set_status(pro_client, appointment.id, "completed")
    assert response.status_code == 200
    assert response.json()["status"] == "completed"


def test_marking_no_show(admin_client, appointment_factory):
    appointment = appointment_factory(past_at(10), status=AppointmentStatus.CONFIRMED)
    assert set_status(admin_client, appointment.id, "no_show").json()["status"] == "no_show"


def test_completing_before_it_starts_is_rejected(pro_client, appointment_factory):
    appointment = appointment_factory(at(10, 0), status=AppointmentStatus.CONFIRMED)
    response = set_status(pro_client, appointment.id, "completed")
    assert response.status_code == 400
    assert response.json()["code"] == "APPOINTMENT_NOT_STARTED"


def test_completing_straight_from_scheduled_is_an_invalid_transition(
    pro_client, appointment_factory
):
    appointment = appointment_factory(past_at(10))
    response = set_status(pro_client, appointment.id, "completed")
    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATUS_TRANSITION"


def test_a_completed_appointment_is_final(pro_client, appointment_factory):
    appointment = appointment_factory(past_at(10), status=AppointmentStatus.COMPLETED)
    assert set_status(pro_client, appointment.id, "no_show").status_code == 409


@pytest.mark.parametrize("status", ["scheduled", "cancelled", "bogus"])
def test_status_endpoint_only_accepts_staff_transitions(pro_client, appointment_factory, status):
    """Cancelling has its own endpoint (cutoff rules); scheduled is only
    set by booking. Anything else is a validation error."""
    appointment = appointment_factory(at(10, 0))
    assert set_status(pro_client, appointment.id, status).status_code == 422


# --- single appointment ---


def test_owner_can_read_their_appointment(user_client, appointment_factory):
    appointment = appointment_factory(at(10, 0))
    response = user_client.get(f"/appointments/{appointment.id}")
    assert response.status_code == 200
    assert response.json()["id"] == appointment.id


def test_others_cannot_read_it(other_user_client, appointment_factory):
    appointment = appointment_factory(at(10, 0))
    assert other_user_client.get(f"/appointments/{appointment.id}").status_code == 403

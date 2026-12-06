"""Available slot scanning.

find_available_slots walks a professional's busy intervals for the day
(active appointments + breaks) in order and carves the gaps between them
into slots. The interesting cases are the
ones where the gaps aren't tidy: appointments that don't line up with the
slot grid, appointments nested inside each other, and "today", where the
window has to be trimmed to now.
"""

from datetime import datetime, time, timedelta, timezone

from app.models.appointment import AppointmentStatus
from app.models.professional import Break, TimeOff
from app.services.availability_service import find_available_slots
from tests.utils import at, book, local_today

# 09:00-18:00 with a 30 minute service
SLOTS_IN_AN_EMPTY_DAY = 18


def tomorrow():
    return local_today() + timedelta(days=1)


def starts(slots):
    return [start for start, _ in slots]


def test_an_empty_day_is_fully_bookable(db_session, professional, service):
    slots = find_available_slots(db_session, professional, service, tomorrow())

    assert len(slots) == SLOTS_IN_AN_EMPTY_DAY
    assert slots[0] == (at(9, 0), at(9, 30))
    assert slots[-1] == (at(17, 30), at(18, 0))


def test_a_booked_slot_is_removed(db_session, professional, service, appointment_factory):
    appointment_factory(at(10, 0))
    slots = find_available_slots(db_session, professional, service, tomorrow())

    assert len(slots) == SLOTS_IN_AN_EMPTY_DAY - 1
    assert at(10, 0) not in starts(slots)


def test_a_cancelled_appointment_does_not_block_slots(
    db_session, professional, service, appointment_factory
):
    appointment_factory(at(10, 0), status=AppointmentStatus.CANCELLED)
    slots = find_available_slots(db_session, professional, service, tomorrow())
    assert len(slots) == SLOTS_IN_AN_EMPTY_DAY


def test_slots_restart_from_the_end_of_a_misaligned_appointment(
    db_session, professional, service, appointment_factory
):
    """An appointment at 10:15-10:45 doesn't sit on the 30 minute grid.
    The gap before it (09:00-10:15) only fits two full slots, and the
    leftover 10:00-10:15 is too short to offer. Afterwards the grid
    restarts at 10:45, not at 11:00 - slots are packed against the gap,
    not against a fixed timetable."""
    appointment_factory(at(10, 15), end_time=at(10, 45))
    slots = starts(find_available_slots(db_session, professional, service, tomorrow()))

    assert slots[:3] == [at(9, 0), at(9, 30), at(10, 45)]


def test_back_to_back_appointments_leave_no_gap(db_session, professional, service, appointment_factory):
    appointment_factory(at(10, 0))
    appointment_factory(at(10, 30))
    slots = starts(find_available_slots(db_session, professional, service, tomorrow()))

    assert at(10, 0) not in slots
    assert at(10, 30) not in slots
    assert at(11, 0) in slots


def test_a_busy_interval_nested_inside_another_does_not_reopen_the_slot(
    db_session, professional, service, appointment_factory
):
    """A 10:30-11:00 break sits entirely inside a 10:00-12:00 appointment.
    Walking them in order, the cursor is already at 12:00 when the nested
    break is processed - it must not be dragged back to 11:00, which would
    offer slots that are actually busy. (Two nested *appointments* can't
    exist any more: the exclusion constraint forbids them.)"""
    appointment_factory(at(10, 0), end_time=at(12, 0))
    professional.breaks = [
        Break(weekday=tomorrow().weekday(), start_time=time(10, 30), end_time=time(11, 0))
    ]
    db_session.commit()
    slots = starts(find_available_slots(db_session, professional, service, tomorrow()))

    assert at(11, 0) not in slots
    assert at(11, 30) not in slots
    assert at(12, 0) in slots


def test_a_full_day_offers_nothing(db_session, professional, service, appointment_factory):
    appointment_factory(at(9, 0), end_time=at(18, 0))
    assert find_available_slots(db_session, professional, service, tomorrow()) == []


def test_today_never_offers_a_slot_in_the_past(db_session, professional, service):
    """Slots already gone by are not on offer - otherwise the API would
    suggest times that POST /appointments then rejects as being in the
    past. They also stay on the service's grid (whole half hours here)."""
    now = datetime.now(timezone.utc)
    slots = find_available_slots(db_session, professional, service, local_today())
    assert all(start >= now for start in starts(slots))
    assert all(start.minute in (0, 30) and start.second == 0 for start in starts(slots))


def test_a_longer_service_gets_fewer_slots(db_session, professional, service_factory):
    long_service = service_factory(name="Full Colour", duration_minutes=90)
    professional.services.append(long_service)
    db_session.commit()
    slots = find_available_slots(db_session, professional, long_service, tomorrow())

    assert len(slots) == 6  # 9 hours / 90 minutes
    assert slots[-1] == (at(16, 30), at(18, 0))


# --- breaks and days off ---


def test_a_break_removes_its_slots(db_session, professional, service):
    professional.breaks = [
        Break(weekday=tomorrow().weekday(), start_time=time(12, 0), end_time=time(13, 0))
    ]
    db_session.commit()
    slots = starts(find_available_slots(db_session, professional, service, tomorrow()))

    assert at(12, 0) not in slots
    assert at(12, 30) not in slots
    assert at(13, 0) in slots
    assert len(slots) == SLOTS_IN_AN_EMPTY_DAY - 2


def test_a_day_off_has_no_slots(db_session, professional, service):
    professional.time_off = [TimeOff(date=tomorrow(), reason="Holiday")]
    db_session.commit()
    assert find_available_slots(db_session, professional, service, tomorrow()) == []


def test_a_weekday_without_working_hours_has_no_slots(db_session, professional, service):
    professional.working_hours = [
        wh for wh in professional.working_hours if wh.weekday != tomorrow().weekday()
    ]
    db_session.commit()
    assert find_available_slots(db_session, professional, service, tomorrow()) == []


def test_other_professionals_bookings_do_not_block(
    db_session, professional, professional_factory, service, appointment_factory
):
    second = professional_factory(name="Sam")
    appointment_factory(at(10, 0), with_professional=second)
    assert len(find_available_slots(db_session, professional, service, tomorrow())) == (
        SLOTS_IN_AN_EMPTY_DAY
    )


# --- through the API ---


def slots_url(professional):
    return f"/professionals/{professional.id}/available-slots"


def get_slots(client, professional, service, day):
    return client.get(
        slots_url(professional), params={"service_id": service.id, "date": day.isoformat()}
    )


def test_available_slots_endpoint_returns_slots(client, professional, service):
    response = get_slots(client, professional, service, tomorrow())
    assert response.status_code == 200
    assert len(response.json()) == SLOTS_IN_AN_EMPTY_DAY


def test_available_slots_are_public(client, professional, service):
    """Browsing has to work before you have an account, otherwise nobody
    can see whether the business has room before signing up."""
    assert get_slots(client, professional, service, tomorrow()).status_code == 200


def test_available_slots_rejects_a_past_date(client, professional, service):
    response = get_slots(client, professional, service, local_today() - timedelta(days=1))
    assert response.status_code == 400
    assert response.json()["code"] == "BUSINESS_RULE_VIOLATION"


def test_available_slots_for_an_unknown_service_is_not_found(client, professional, service):
    response = client.get(
        slots_url(professional),
        params={"service_id": service.id + 999, "date": tomorrow().isoformat()},
    )
    assert response.status_code == 404


def test_a_service_the_professional_does_not_offer_has_no_slots(
    client, professional, service_factory
):
    other_service = service_factory(name="Massage")
    assert get_slots(client, professional, other_service, tomorrow()).json() == []


# --- Redis cache ---


def test_slots_are_cached_and_invalidated_by_a_booking(
    client, user_client, professional, service, fake_redis
):
    """First read fills the cache; a booking bumps the professional's
    version so the next read recomputes instead of serving the stale list."""
    assert len(get_slots(client, professional, service, tomorrow()).json()) == SLOTS_IN_AN_EMPTY_DAY
    assert any(k.startswith(f"slots:{professional.id}:v") for k in fake_redis.keys())

    assert book(user_client, service, professional, at(10, 0)).status_code == 201

    slots = get_slots(client, professional, service, tomorrow()).json()
    assert len(slots) == SLOTS_IN_AN_EMPTY_DAY - 1


def test_a_cached_response_is_served_from_redis(client, professional, service, monkeypatch):
    get_slots(client, professional, service, tomorrow())

    def must_not_run(*args, **kwargs):
        raise AssertionError("should have been served from the cache")

    monkeypatch.setattr("app.services.slot_cache.find_available_slots", must_not_run)
    assert len(get_slots(client, professional, service, tomorrow()).json()) == SLOTS_IN_AN_EMPTY_DAY


def test_slots_still_work_when_redis_is_down(client, professional, service, monkeypatch):
    import redis

    class BrokenRedis:
        def __getattr__(self, name):
            def fail(*args, **kwargs):
                raise redis.ConnectionError("down")

            return fail

    monkeypatch.setattr("app.services.slot_cache.get_redis", lambda: BrokenRedis())
    response = get_slots(client, professional, service, tomorrow())
    assert response.status_code == 200
    assert len(response.json()) == SLOTS_IN_AN_EMPTY_DAY

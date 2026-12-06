"""Professionals and schedule management over HTTP."""

from datetime import timedelta

from tests.utils import at, local_today


def test_professionals_are_public_and_filterable_by_service(
    client, professional, professional_factory, service_factory
):
    massage = service_factory(name="Massage")
    professional_factory(name="Sam", services=[massage])

    assert len(client.get("/professionals").json()) == 2
    only = client.get("/professionals", params={"service_id": massage.id}).json()
    assert [p["name"] for p in only] == ["Sam"]


def test_inactive_professionals_are_hidden(client, admin_client, professional):
    admin_client.patch(f"/professionals/{professional.id}", json={"is_active": False})
    assert client.get("/professionals").json() == []


def test_creating_with_an_unknown_service_is_not_found(admin_client):
    response = admin_client.post("/professionals", json={"name": "Jo", "service_ids": [999]})
    assert response.status_code == 404


def test_replacing_working_hours(admin_client, client, professional):
    response = admin_client.put(
        f"/professionals/{professional.id}/working-hours",
        json={
            "hours": [
                {"weekday": 0, "start_time": "09:00", "end_time": "17:00"},
                {"weekday": 2, "start_time": "12:00", "end_time": "20:00"},
            ]
        },
    )
    assert response.status_code == 200

    schedule = client.get(f"/professionals/{professional.id}/schedule").json()
    # PUT replaces the whole week: the five other days are now days off
    assert [h["weekday"] for h in schedule["working_hours"]] == [0, 2]


def test_working_hours_must_end_after_they_start(admin_client, professional):
    response = admin_client.put(
        f"/professionals/{professional.id}/working-hours",
        json={"hours": [{"weekday": 0, "start_time": "17:00", "end_time": "09:00"}]},
    )
    assert response.status_code == 422


def test_a_weekday_can_only_appear_once(admin_client, professional):
    response = admin_client.put(
        f"/professionals/{professional.id}/working-hours",
        json={
            "hours": [
                {"weekday": 0, "start_time": "09:00", "end_time": "12:00"},
                {"weekday": 0, "start_time": "13:00", "end_time": "17:00"},
            ]
        },
    )
    assert response.status_code == 422


def test_weekday_must_be_in_range(admin_client, professional):
    response = admin_client.put(
        f"/professionals/{professional.id}/working-hours",
        json={"hours": [{"weekday": 7, "start_time": "09:00", "end_time": "17:00"}]},
    )
    assert response.status_code == 422


def test_overlapping_breaks_are_rejected(admin_client, professional):
    response = admin_client.put(
        f"/professionals/{professional.id}/breaks",
        json={
            "breaks": [
                {"weekday": 1, "start_time": "12:00", "end_time": "13:00"},
                {"weekday": 1, "start_time": "12:30", "end_time": "14:00"},
            ]
        },
    )
    assert response.status_code == 422


def test_adding_and_removing_time_off(admin_client, client, professional):
    day = (local_today() + timedelta(days=5)).isoformat()
    created = admin_client.post(
        f"/professionals/{professional.id}/time-off", json={"date": day, "reason": "Holiday"}
    )
    assert created.status_code == 201
    assert client.get(f"/professionals/{professional.id}/schedule").json()["time_off"][0]["date"] == day

    duplicate = admin_client.post(f"/professionals/{professional.id}/time-off", json={"date": day})
    assert duplicate.status_code == 409

    time_off_id = created.json()["id"]
    removed = admin_client.delete(f"/professionals/{professional.id}/time-off/{time_off_id}")
    assert removed.status_code == 204
    assert client.get(f"/professionals/{professional.id}/schedule").json()["time_off"] == []


def test_time_off_on_a_day_with_bookings_conflicts(admin_client, professional, appointment_factory):
    """Refuse instead of silently leaving customers booked on a day the
    professional isn't there."""
    appointment_factory(at(10, 0))
    response = admin_client.post(
        f"/professionals/{professional.id}/time-off", json={"date": at(10, 0).date().isoformat()}
    )
    assert response.status_code == 409
    assert response.json()["details"] == {"active_appointments": 1}


def test_time_off_in_the_past_is_rejected(admin_client, professional):
    yesterday = (local_today() - timedelta(days=1)).isoformat()
    response = admin_client.post(f"/professionals/{professional.id}/time-off", json={"date": yesterday})
    assert response.status_code == 400


def test_schedule_changes_invalidate_cached_slots(admin_client, client, professional, service):
    day = (local_today() + timedelta(days=1)).isoformat()
    url = f"/professionals/{professional.id}/available-slots"
    params = {"service_id": service.id, "date": day}
    assert len(client.get(url, params=params).json()) == 18

    admin_client.put(
        f"/professionals/{professional.id}/working-hours",
        json={
            "hours": [
                {"weekday": d, "start_time": "09:00", "end_time": "12:00"} for d in range(7)
            ]
        },
    )
    assert len(client.get(url, params=params).json()) == 6

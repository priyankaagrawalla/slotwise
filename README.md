# SlotWise

[![CI](https://github.com/priyankaagrawalla/slotwise/actions/workflows/ci.yml/badge.svg)](https://github.com/priyankaagrawalla/slotwise/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.13-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-336791?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white)

An appointment booking API built with FastAPI + PostgreSQL. Customers book
services with a professional; professionals manage their working hours,
breaks and days off; the system guarantees no double bookings, even under
concurrent requests.

**Contents:** [Features](#features) ·
[Architecture](#architecture) · [Quick start](#quick-start-docker) ·
[Usage example](#usage-example) · [Endpoints](#main-endpoints) ·
[Errors](#error-format) · [Design decisions](#design-decisions) ·
[Tests](#running-tests)

## Features

- **Professionals & availability** - weekly working hours, recurring breaks
  and days off per professional; each professional offers a set of services.
- **Conflict-safe booking** - a row lock serialises bookings per professional,
  and a PostgreSQL exclusion constraint makes overlapping active
  appointments impossible at the database level.
- **Idempotent booking** - send an `Idempotency-Key` header and a retried
  request returns the original appointment instead of booking twice.
- **Appointment lifecycle** - `scheduled -> confirmed -> completed / no_show`,
  `cancelled` from scheduled or confirmed. Invalid transitions are rejected.
- **Cancellation rules** - customers can't cancel or reschedule within
  `CANCELLATION_CUTOFF_HOURS` of the start; staff can. Nothing can be
  changed once it has started.
- **Booking history** - pagination, filtering (time, status, professional,
  date range) and sorting.
- **Reminders** - an in-process background worker sends a reminder (logged
  notification) before each appointment, safe with multiple workers.
- **Redis** - caches available slots (versioned keys, invalidated on every
  calendar change) and rate-limits login and booking. Optional: the API
  works without it.
- **Consistent errors** - every error is `{"detail": ..., "code": ...}`
  with the right HTTP status.
- **Structured logging** - JSON log lines with a per-request `X-Request-ID`.

## Tech stack

- Python 3.13, FastAPI, Pydantic
- PostgreSQL + SQLAlchemy 2 (psycopg 3 driver), Alembic migrations
- Redis (cache + rate limiting)
- JWT auth (python-jose + passlib/bcrypt)
- Docker + Docker Compose
- pytest (real Postgres, fakeredis) + GitHub Actions

## Project structure

```
app/
  core/        config, errors, logging, JWT/auth deps, Redis, rate limiting
  database/    engine, session, declarative base
  models/      SQLAlchemy models
  schemas/     Pydantic request/response models
  services/    business logic: booking, availability, slot cache, reminders
  routers/     FastAPI endpoints (HTTP only - no business rules)
  seed.py      demo data
alembic/       DB migrations
tests/         pytest suite, fixtures in conftest.py
```

The service layer raises domain errors (`app/core/errors.py`) and knows
nothing about HTTP. Exception handlers in `app/main.py` turn them into
responses, so routers stay thin.

## Architecture

```mermaid
flowchart LR
    C[Client] -->|JWT| R[Routers<br/>HTTP only]
    R --> S[Services<br/>business rules]
    S --> DB[(PostgreSQL<br/>source of truth)]
    S -.->|slot cache<br/>rate limits| RD[(Redis<br/>optional)]
    W[Reminder worker<br/>in-process loop] -->|FOR UPDATE SKIP LOCKED| DB
    W --> N[Notifications<br/>structured logs]
```

How a booking is protected from double booking:

```mermaid
sequenceDiagram
    participant A as Request A
    participant B as Request B
    participant DB as PostgreSQL
    A->>DB: SELECT professional FOR UPDATE
    B->>DB: SELECT professional FOR UPDATE (waits)
    A->>DB: overlap check -> free, INSERT, COMMIT
    DB-->>B: lock released
    B->>DB: overlap check -> taken
    B-->>B: 409 APPOINTMENT_OVERLAP
    Note over DB: EXCLUDE constraint rejects any overlap<br/>that slips past the check
```

### Data model

```mermaid
erDiagram
    USERS ||--o{ APPOINTMENTS : books
    USERS ||--o| PROFESSIONALS : "is (optional login)"
    PROFESSIONALS ||--o{ APPOINTMENTS : "is booked for"
    SERVICES ||--o{ APPOINTMENTS : "is booked as"
    PROFESSIONALS }o--o{ SERVICES : offers
    PROFESSIONALS ||--o{ WORKING_HOURS : has
    PROFESSIONALS ||--o{ BREAKS : has
    PROFESSIONALS ||--o{ TIME_OFF : has
    APPOINTMENTS ||--o| IDEMPOTENCY_KEYS : "created by"
```

## Quick start (Docker)

```bash
cp .env.example .env          # then set SECRET_KEY and passwords
docker compose up --build     # API on :8000, runs migrations on start
docker compose exec api python -m app.seed   # optional demo data
```

Docs: `http://localhost:8000/docs` - health: `http://localhost:8000/health`.

## Local development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
docker compose up -d db redis
alembic upgrade head
python -m app.seed            # optional
uvicorn app.main:app --reload
```

Generate a real `SECRET_KEY` with
`python3 -c "import secrets; print(secrets.token_hex(32))"`.

## Usage example

After `python -m app.seed` (which creates two professionals and three
services):

```bash
# register + log in
curl -X POST localhost:8000/auth/register -H 'Content-Type: application/json' \
  -d '{"email": "me@example.com", "password": "a-long-password"}'
TOKEN=$(curl -s -X POST localhost:8000/auth/login \
  -d 'username=me@example.com&password=a-long-password' | jq -r .access_token)

# who offers a hair cut, and when are they free?
curl 'localhost:8000/professionals?service_id=1'
curl 'localhost:8000/professionals/1/available-slots?service_id=1&date=2027-01-04'

# book - safe to retry with the same Idempotency-Key
curl -X POST localhost:8000/appointments \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: 3f1c9a2e-booking-1' \
  -d '{"service_id": 1, "professional_id": 1, "start_time": "2027-01-04T10:00:00+03:00"}'

# my upcoming appointments, newest first
curl -H "Authorization: Bearer $TOKEN" \
  'localhost:8000/appointments/me?time_filter=upcoming&sort=-start_time'
```

## Configuration

All settings come from environment variables / `.env` (see
[`.env.example`](.env.example)):

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | - | PostgreSQL connection string |
| `SECRET_KEY` | - | JWT signing key |
| `BUSINESS_TIMEZONE` | `Europe/Istanbul` | Timezone for working hours |
| `CANCELLATION_CUTOFF_HOURS` | `2` | Customer cancel/reschedule cutoff |
| `REDIS_URL` | unset | Enables slot cache + rate limiting |
| `SLOTS_CACHE_TTL_SECONDS` | `60` | Slot cache lifetime |
| `RATE_LIMIT_LOGIN_PER_MINUTE` | `10` | Per IP |
| `RATE_LIMIT_BOOKING_PER_MINUTE` | `30` | Per user |
| `REMINDERS_ENABLED` | `false` | Run the reminder worker |
| `REMINDER_LEAD_HOURS` | `24` | How long before the start to remind |
| `LOG_JSON` / `LOG_LEVEL` | `true` / `INFO` | Logging format and level |

## Running tests

Tests use a separate database - they drop and recreate every table:

```bash
docker compose exec db createdb -U booking_user booking_test
pytest
```

Coverage: `pytest --cov=app --cov-report=term-missing`. Redis is replaced
with `fakeredis`, so no Redis server is needed for tests.

## Main endpoints

**Auth**
- `POST /auth/register`, `POST /auth/login` (rate-limited), `GET /auth/me`

**Services**
- `GET /services`, `GET /services/{id}`
- `POST / PATCH / DELETE /services/{id}` (admin)

**Professionals**
- `GET /professionals?service_id=`, `GET /professionals/{id}`
- `GET /professionals/{id}/schedule` - hours, breaks, upcoming days off
- `GET /professionals/{id}/available-slots?service_id=&date=YYYY-MM-DD` (cached)
- `POST /professionals`, `PATCH /professionals/{id}` (admin)
- `PUT /professionals/{id}/working-hours` (admin or that professional)
- `PUT /professionals/{id}/breaks` (admin or that professional)
- `POST /professionals/{id}/time-off`, `DELETE /professionals/{id}/time-off/{time_off_id}`

**Appointments**
- `POST /appointments` - book (`Idempotency-Key` header supported, rate-limited)
- `GET /appointments/me?time_filter=&status=&professional_id=&date_from=&date_to=&sort=-start_time`
- `GET /appointments?...&user_id=` - admin: everything; professional: own calendar
- `GET /appointments/{id}`
- `POST /appointments/{id}/cancel` - optional `{"reason": "..."}`
- `PATCH /appointments/{id}/reschedule`
- `PATCH /appointments/{id}/status` - `confirmed | completed | no_show` (staff)

## Roles

| Role | Can do |
|---|---|
| `user` | book, view/cancel/reschedule own appointments (outside the cutoff) |
| `professional` | manage own schedule; confirm/complete/no-show/cancel/reschedule appointments booked with them |
| `admin` | everything |

New users always register as `user`. Linking a user to a professional
(`user_id` on `POST /professionals`) gives them the `professional` role.
To make an admin, update the DB directly:

```sql
UPDATE users SET role = 'ADMIN' WHERE email = 'someone@example.com';
```

## Error format

```json
{"detail": "This time slot overlaps with an existing appointment", "code": "APPOINTMENT_OVERLAP"}
```

| Status | Codes |
|---|---|
| 400 | `APPOINTMENT_IN_PAST`, `OUTSIDE_WORKING_HOURS`, `PROFESSIONAL_UNAVAILABLE`, `SERVICE_NOT_OFFERED`, `CANCELLATION_CUTOFF`, `APPOINTMENT_ALREADY_STARTED`, `APPOINTMENT_NOT_STARTED` |
| 401 / 403 / 404 | `UNAUTHORIZED`, `FORBIDDEN`, `NOT_FOUND` |
| 409 | `APPOINTMENT_OVERLAP`, `INVALID_STATUS_TRANSITION`, `CONFLICT` |
| 422 | `VALIDATION_ERROR` (with an `errors` list), `IDEMPOTENCY_KEY_REUSED` |
| 429 | `RATE_LIMITED` (with `Retry-After`) |

## Design decisions

- **Timestamps are stored in UTC** (`TIMESTAMPTZ`), and `start_time` must be
  timezone-aware. Working hours, breaks and days off are wall-clock values
  in `BUSINESS_TIMEZONE`, converted per date (so DST is handled).
- **Double booking is prevented twice.** `SELECT ... FOR UPDATE` on the
  professional serialises bookings for that person, so the overlap check
  is reliable and returns a friendly 409. The `EXCLUDE USING gist`
  constraint on `(professional_id, tstzrange(start, end))` for active
  statuses is the backstop if anything bypasses that path.
- **Idempotency keys live in Postgres**, written in the same transaction
  as the appointment - a key can never exist without its booking.
  Keys are scoped per user; reusing one with a different body is a 422.
- **Cancelling is a soft delete** - only the status changes, with
  `cancelled_at` and an optional reason.
- **Rescheduling keeps the originally booked duration** and resets the
  status to `scheduled` (needs re-confirming) and the reminder.
- **Slot cache invalidation via version keys** - every calendar change does
  one `INCR`; stale keys are simply never read again and expire by TTL.
- **Redis fails open** - if it's down, slots are computed from the DB and
  rate limiting is skipped, rather than taking the API down with it.
- **Reminders without a broker** - the appointment row is the job.
  `FOR UPDATE SKIP LOCKED` lets several API workers run the loop without
  double-sending. Swap `send_appointment_reminder` for email/SMS.
- **Tests run on Postgres, not SQLite** - the exclusion constraint,
  `TIMESTAMPTZ` and row locks don't exist there. Each test is rolled back
  via a savepoint-bound session; the concurrency tests use real commits
  on separate connections to reproduce actual races.

## Migrating from the previous version

`alembic upgrade head` handles it: `active` appointments become
`scheduled`, and if any services or appointments exist, a "Default
Professional" is created who offers every service, works 09:00-18:00 daily
(the old hardcoded hours) and owns all existing appointments.

API changes for existing clients:
- `POST /appointments` now requires `professional_id`.
- Available slots moved to `GET /professionals/{id}/available-slots`.
- Status `active` is now `scheduled`.
- Duplicate email on register returns 409 (was 400); invalid status
  changes return 409 (was 400).

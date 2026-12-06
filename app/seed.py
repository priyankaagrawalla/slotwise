"""Demo data: an admin, two professionals with schedules, and services.

    python -m app.seed

Credentials come from environment variables (see .env.example), never from
this file. Safe to run more than once - existing rows are left alone.
"""

import os
import sys
from datetime import time

from dotenv import load_dotenv

from app.core.security import hash_password
from app.database.session import SessionLocal
from app.models import Break, Professional, Service, User, WorkingHours
from app.models.user import UserRole

SERVICES = [("Hair Cut", 30), ("Beard Trim", 15), ("Full Colour", 90)]
PROFESSIONALS = ["Alex Morgan", "Sam Rivera"]


def _get_or_create_user(db, email: str, password: str, role: UserRole) -> User:
    user = db.query(User).filter(User.email == email).one_or_none()
    if user is None:
        user = User(email=email, hashed_password=hash_password(password), role=role)
        db.add(user)
        db.flush()
    return user


def main() -> None:
    load_dotenv()  # SEED_* live in .env next to the other settings
    admin_email = os.environ.get("SEED_ADMIN_EMAIL")
    admin_password = os.environ.get("SEED_ADMIN_PASSWORD")
    pro_password = os.environ.get("SEED_PROFESSIONAL_PASSWORD")
    if not (admin_email and admin_password and pro_password):
        sys.exit(
            "Set SEED_ADMIN_EMAIL, SEED_ADMIN_PASSWORD and SEED_PROFESSIONAL_PASSWORD first."
        )

    with SessionLocal() as db:
        _get_or_create_user(db, admin_email, admin_password, UserRole.ADMIN)

        services = []
        for name, minutes in SERVICES:
            service = db.query(Service).filter(Service.name == name).one_or_none()
            if service is None:
                service = Service(name=name, duration_minutes=minutes)
                db.add(service)
            services.append(service)
        db.flush()

        for index, name in enumerate(PROFESSIONALS, start=1):
            if db.query(Professional).filter(Professional.name == name).first():
                continue
            account = _get_or_create_user(
                db, f"pro{index}@example.com", pro_password, UserRole.PROFESSIONAL
            )
            professional = Professional(name=name, user_id=account.id, services=services)
            # Monday-Saturday 09:00-18:00, lunch 12:30-13:30
            professional.working_hours = [
                WorkingHours(weekday=d, start_time=time(9), end_time=time(18)) for d in range(6)
            ]
            professional.breaks = [
                Break(weekday=d, start_time=time(12, 30), end_time=time(13, 30)) for d in range(6)
            ]
            db.add(professional)

        db.commit()
    print("Seed data ready.")


if __name__ == "__main__":
    main()

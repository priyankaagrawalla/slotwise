# Import all models here so Base.metadata / Alembic sees every table.
from app.models.user import User  # noqa: F401
from app.models.professional import (  # noqa: F401
    Break,
    Professional,
    TimeOff,
    WorkingHours,
    professional_services,
)
from app.models.service import Service  # noqa: F401
from app.models.appointment import Appointment  # noqa: F401
from app.models.idempotency import IdempotencyKey  # noqa: F401

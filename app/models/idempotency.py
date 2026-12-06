from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, func

from app.database.base import Base


class IdempotencyKey(Base):
    """Remembers which appointment a client's Idempotency-Key produced.

    Stored in Postgres, in the same transaction as the appointment itself:
    either both rows exist or neither does, so a retry can never find a
    key without its appointment (which a separate cache could allow).
    """

    __tablename__ = "idempotency_keys"
    __table_args__ = (
        # Keys are scoped per user - two clients picking the same UUID
        # must not see each other's bookings.
        UniqueConstraint("user_id", "key", name="uq_idempotency_keys_user_key"),
    )

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    key = Column(String(255), nullable=False)
    # sha256 of the request body, to detect a key reused for a different booking
    request_hash = Column(String(64), nullable=False)
    appointment_id = Column(
        Integer, ForeignKey("appointments.id", ondelete="CASCADE"), nullable=False
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

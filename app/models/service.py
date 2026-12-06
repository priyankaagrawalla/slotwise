from sqlalchemy import CheckConstraint, Column, Integer, String
from sqlalchemy.orm import relationship

from app.database.base import Base
from app.models.professional import professional_services


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (
        CheckConstraint("duration_minutes > 0", name="ck_services_duration_positive"),
    )

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)  # e.g. "Hair Cut"
    duration_minutes = Column(Integer, nullable=False)  # e.g. 30

    appointments = relationship("Appointment", back_populates="service")
    professionals = relationship(
        "Professional", secondary=professional_services, back_populates="services"
    )

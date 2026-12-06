"""professionals, availability, appointment statuses, idempotency

Revision ID: 7c2e9a41d3b8
Revises: 0ff5ba0c726c
Create Date: 2026-12-06 10:00:00

What changes for existing data:
- appointment status ACTIVE is renamed to SCHEDULED (same meaning), and
  CONFIRMED / NO_SHOW are added.
- users can now have the PROFESSIONAL role.
- appointments get a professional_id. If the database already has
  services or appointments, a "Default Professional" is created who
  offers every service, works 09:00-18:00 every day (the old hardcoded
  hours) and owns every existing appointment - so nothing that was
  bookable before stops being bookable.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "7c2e9a41d3b8"
down_revision: Union[str, None] = "0ff5ba0c726c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Postgres refuses to *use* an enum value in the same transaction that
    # added it, and the exclusion constraint below references CONFIRMED.
    # So the enum changes are committed on their own first.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE userrole ADD VALUE IF NOT EXISTS 'PROFESSIONAL'")
        op.execute("ALTER TYPE appointmentstatus RENAME VALUE 'ACTIVE' TO 'SCHEDULED'")
        op.execute("ALTER TYPE appointmentstatus ADD VALUE IF NOT EXISTS 'CONFIRMED'")
        op.execute("ALTER TYPE appointmentstatus ADD VALUE IF NOT EXISTS 'NO_SHOW'")

    # Needed for "professional_id WITH =" inside a GiST exclusion constraint
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")

    op.create_check_constraint(
        "ck_services_duration_positive", "services", "duration_minutes > 0"
    )

    op.create_table(
        "professionals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
            unique=True,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("bio", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "professional_services",
        sa.Column(
            "professional_id",
            sa.Integer(),
            sa.ForeignKey("professionals.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "service_id",
            sa.Integer(),
            sa.ForeignKey("services.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_table(
        "working_hours",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "professional_id",
            sa.Integer(),
            sa.ForeignKey("professionals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("end_time", sa.Time(), nullable=False),
        sa.UniqueConstraint(
            "professional_id", "weekday", name="uq_working_hours_professional_weekday"
        ),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_working_hours_weekday"),
        sa.CheckConstraint("end_time > start_time", name="ck_working_hours_range"),
    )
    op.create_table(
        "breaks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "professional_id",
            sa.Integer(),
            sa.ForeignKey("professionals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("end_time", sa.Time(), nullable=False),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_breaks_weekday"),
        sa.CheckConstraint("end_time > start_time", name="ck_breaks_range"),
    )
    op.create_index("ix_breaks_professional_id", "breaks", ["professional_id"])
    op.create_table(
        "time_off",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "professional_id",
            sa.Integer(),
            sa.ForeignKey("professionals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("reason", sa.String(200), nullable=True),
        sa.UniqueConstraint("professional_id", "date", name="uq_time_off_professional_date"),
    )

    # --- appointments: new columns ---
    op.add_column("appointments", sa.Column("professional_id", sa.Integer(), nullable=True))
    op.add_column(
        "appointments", sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "appointments", sa.Column("cancellation_reason", sa.String(500), nullable=True)
    )
    op.add_column(
        "appointments", sa.Column("reminder_sent_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "appointments",
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.add_column(
        "appointments",
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    # --- data migration: a default professional for pre-existing data ---
    op.execute(
        """
        DO $$
        DECLARE pro_id integer;
        BEGIN
            IF EXISTS (SELECT 1 FROM services) OR EXISTS (SELECT 1 FROM appointments) THEN
                INSERT INTO professionals (name) VALUES ('Default Professional')
                RETURNING id INTO pro_id;

                INSERT INTO professional_services (professional_id, service_id)
                SELECT pro_id, id FROM services;

                INSERT INTO working_hours (professional_id, weekday, start_time, end_time)
                SELECT pro_id, d, '09:00', '18:00' FROM generate_series(0, 6) AS d;

                UPDATE appointments SET professional_id = pro_id;
            END IF;
        END $$;
        """
    )
    op.alter_column("appointments", "professional_id", nullable=False)
    op.create_foreign_key(
        "appointments_professional_id_fkey",
        "appointments",
        "professionals",
        ["professional_id"],
        ["id"],
    )

    # --- appointments: constraints and indexes ---
    op.create_check_constraint(
        "ck_appointments_time_range", "appointments", "end_time > start_time"
    )
    op.execute(
        """
        ALTER TABLE appointments ADD CONSTRAINT ex_appointments_no_overlap
        EXCLUDE USING gist (
            professional_id WITH =,
            tstzrange(start_time, end_time, '[)') WITH &&
        ) WHERE (status IN ('SCHEDULED', 'CONFIRMED'))
        """
    )
    op.create_index("ix_appointments_user_start", "appointments", ["user_id", "start_time"])
    op.create_index(
        "ix_appointments_professional_start", "appointments", ["professional_id", "start_time"]
    )
    op.create_index(
        "ix_appointments_reminder_due",
        "appointments",
        ["start_time"],
        postgresql_where=sa.text(
            "reminder_sent_at IS NULL AND status IN ('SCHEDULED', 'CONFIRMED')"
        ),
    )

    op.create_table(
        "idempotency_keys",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column(
            "appointment_id",
            sa.Integer(),
            sa.ForeignKey("appointments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("user_id", "key", name="uq_idempotency_keys_user_key"),
    )


def downgrade() -> None:
    op.drop_table("idempotency_keys")
    op.drop_index("ix_appointments_reminder_due", table_name="appointments")
    op.drop_index("ix_appointments_professional_start", table_name="appointments")
    op.drop_index("ix_appointments_user_start", table_name="appointments")
    op.drop_constraint("ex_appointments_no_overlap", "appointments")
    op.drop_constraint("ck_appointments_time_range", "appointments")
    op.drop_constraint("appointments_professional_id_fkey", "appointments", type_="foreignkey")
    for column in (
        "updated_at",
        "created_at",
        "reminder_sent_at",
        "cancellation_reason",
        "cancelled_at",
        "professional_id",
    ):
        op.drop_column("appointments", column)

    op.drop_table("time_off")
    op.drop_index("ix_breaks_professional_id", table_name="breaks")
    op.drop_table("breaks")
    op.drop_table("working_hours")
    op.drop_table("professional_services")
    op.drop_table("professionals")
    op.drop_constraint("ck_services_duration_positive", "services")

    # Postgres can't drop enum values. Fold the new statuses back into the
    # old ones and rename SCHEDULED back; CONFIRMED/NO_SHOW/PROFESSIONAL
    # stay defined on the type but unused.
    op.execute("UPDATE appointments SET status = 'SCHEDULED' WHERE status = 'CONFIRMED'")
    op.execute("UPDATE appointments SET status = 'CANCELLED' WHERE status = 'NO_SHOW'")
    op.execute("UPDATE users SET role = 'USER' WHERE role = 'PROFESSIONAL'")
    op.execute("ALTER TYPE appointmentstatus RENAME VALUE 'SCHEDULED' TO 'ACTIVE'")


"""SQLModel database schema for Medical Services, Specialties, and Doctor Schedules."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlmodel import Field, SQLModel


class ServicioMedicoDB(SQLModel, table=True):
    """PostgreSQL persistence model for medical services and specialties."""

    __tablename__ = "servicio_medico"
    __table_args__ = (
        sa.Index(
            "ix_servicio_medico_nombre_lower",
            sa.text("lower(nombre)"),
            unique=True,
        ),
    )

    id: str = Field(
        default_factory=lambda: str(uuid4()),
        primary_key=True,
        max_length=64,
    )
    nombre: str = Field(nullable=False, max_length=100, unique=True, index=True)
    descripcion: str = Field(nullable=False, max_length=500)
    requisitos: str = Field(nullable=False, max_length=500)
    is_active: bool = Field(default=True, nullable=False, index=True)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


class HorarioAtencionDB(SQLModel, table=True):
    """PostgreSQL persistence model for recurring weekly doctor schedules."""

    __tablename__ = "horario_atencion"

    id: str = Field(
        default_factory=lambda: str(uuid4()),
        primary_key=True,
        max_length=64,
    )
    service_id: str = Field(
        sa_column=sa.Column(
            sa.String(64),
            sa.ForeignKey("servicio_medico.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        )
    )
    doctor_id: UUID = Field(
        sa_column=sa.Column(
            sa.Uuid(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    day_of_week: str = Field(nullable=False, max_length=16, index=True)
    start_time: time = Field(nullable=False)
    end_time: time = Field(nullable=False)
    max_tokens: int = Field(nullable=False)
    effective_from: date | None = Field(default=None)
    effective_until: date | None = Field(default=None)
    is_active: bool = Field(default=True, nullable=False, index=True)


class ScheduleDateOverrideDB(SQLModel, table=True):
    """Date-specific closure and extra capacity for one weekly block."""

    __tablename__ = "schedule_date_override"
    __table_args__ = (sa.CheckConstraint("extra_capacity >= 0", name="ck_schedule_extra_capacity"),)

    schedule_id: str = Field(
        sa_column=sa.Column(sa.String(64), sa.ForeignKey("horario_atencion.id"), primary_key=True),
    )
    target_date: date = Field(primary_key=True)
    is_blocked: bool = Field(default=False, nullable=False)
    extra_capacity: int = Field(default=0, nullable=False)

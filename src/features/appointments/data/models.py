"""SQLModel ORM schemas for Medical Appointments, Daily Counters, and Sanctions."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlmodel import Field, SQLModel


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ColaDiariaDB(SQLModel, table=True):
    """Atomic sequence lock row per (service_id, doctor_id, target_date)."""

    __tablename__ = "cola_diaria"
    __table_args__ = (
        sa.UniqueConstraint(
            "service_id",
            "doctor_id",
            "target_date",
            name="uq_cola_diaria_slot",
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    service_id: str = Field(
        sa_column=sa.Column(
            sa.String(64),
            sa.ForeignKey("servicio_medico.id", ondelete="RESTRICT"),
            nullable=False,
        )
    )
    doctor_id: UUID = Field(
        sa_column=sa.Column(
            sa.Uuid(),
            sa.ForeignKey("user.id", ondelete="RESTRICT"),
            nullable=False,
        )
    )
    target_date: date = Field(nullable=False)
    last_number: int = Field(default=0, nullable=False)


class FichaMedicaDB(SQLModel, table=True):
    """PostgreSQL persistence model for sequential medical appointment tokens."""

    __tablename__ = "ficha_medica"
    __table_args__ = (
        sa.UniqueConstraint(
            "service_id",
            "doctor_id",
            "target_date",
            "token_number",
            name="uq_ficha_medica_slot_number",
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    paciente_id: UUID = Field(
        sa_column=sa.Column(
            sa.Uuid(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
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
            sa.ForeignKey("user.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        )
    )
    target_date: date = Field(nullable=False, index=True)
    token_number: int = Field(nullable=False)
    estimated_time: datetime = Field(nullable=False)
    schedule_id: Optional[str] = Field(default=None, max_length=64, index=True)
    turno: Optional[str] = Field(default=None, max_length=8)
    reagendado: bool = Field(default=False, nullable=False)
    rescheduled_at: Optional[datetime] = Field(default=None, nullable=True)
    estado: str = Field(nullable=False, max_length=32, index=True)
    umbral_alerta: Optional[int] = Field(default=None, nullable=True)
    alerta_enviada: bool = Field(default=False, nullable=False)
    called_at: Optional[datetime] = Field(default=None, nullable=True)
    tolerance_expires_at: Optional[datetime] = Field(default=None, nullable=True)
    completed_at: Optional[datetime] = Field(default=None, nullable=True)
    created_at: datetime = Field(default_factory=_utc_now, nullable=False)
    updated_at: datetime = Field(default_factory=_utc_now, nullable=False)


class SancionPacienteDB(SQLModel, table=True):
    """PostgreSQL persistence model for 48-hour patient non-attendance sanctions."""

    __tablename__ = "sancion_paciente"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    paciente_id: UUID = Field(
        sa_column=sa.Column(
            sa.Uuid(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    appointment_id: Optional[UUID] = Field(
        default=None,
        sa_column=sa.Column(
            sa.Uuid(),
            sa.ForeignKey("ficha_medica.id", ondelete="SET NULL"),
            nullable=True,
            unique=True,
        ),
    )
    start_time: datetime = Field(nullable=False)
    expires_at: datetime = Field(nullable=False, index=True)
    is_active: bool = Field(default=True, nullable=False, index=True)
    created_at: datetime = Field(default_factory=_utc_now, nullable=False)


class ImpugnacionSancionDB(SQLModel, table=True):
    """PostgreSQL persistence model for patient sanction appeals (CU-09 / CU-10)."""

    __tablename__ = "impugnacion_sancion"
    __table_args__ = (
        sa.Index(
            "uq_impugnacion_pending_sancion",
            "sancion_id",
            unique=True,
            postgresql_where=sa.text("estado = 'PENDIENTE_DE_REVISION'"),
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    sancion_id: UUID = Field(
        sa_column=sa.Column(
            sa.Uuid(),
            sa.ForeignKey("sancion_paciente.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    paciente_id: UUID = Field(
        sa_column=sa.Column(
            sa.Uuid(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    motivo: str = Field(nullable=False, max_length=1000)
    evidencia_url: str = Field(nullable=False, max_length=512)
    estado: str = Field(nullable=False, max_length=32, index=True)
    motivo_rechazo: Optional[str] = Field(default=None, nullable=True, max_length=500)
    resolved_at: Optional[datetime] = Field(default=None, nullable=True)
    created_at: datetime = Field(default_factory=_utc_now, nullable=False)

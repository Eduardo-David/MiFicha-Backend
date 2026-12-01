"""SQLModel database schema for Medical Services and Specialties."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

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

"""Pure domain entities for Medical Services and Specialties.

Zero external dependencies: only Python standard library.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from enum import Enum
from typing import Iterable, List

from .exceptions import (
    CapacidadExcedidaError,
    HorarioTraslapadoError,
    ServiceValidationError,
)

DEFAULT_SLOT_MINUTES: int = 15


def _generate_service_id() -> str:
    """Factory for string UUID service identifiers."""
    return str(uuid.uuid4())


@dataclass(slots=True)
class ServicioMedico:
    """Represents a medical service or specialty offered by the hospital.

    Business rules:
    - Required text fields (id, nombre, descripcion, requisitos) cannot be blank.
    - Deactivation is strictly logical (`is_active = False`) to preserve
      historical appointment records and tokens (RN-02).
    """

    id: str = field(default_factory=_generate_service_id)
    nombre: str = ""
    descripcion: str = ""
    requisitos: str = ""
    is_active: bool = True
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        """Normalize and validate domain invariants on construction."""
        self.id = self._require_non_empty(self.id, "id")
        self.nombre = self._require_non_empty(self.nombre, "nombre")
        self.descripcion = self._require_non_empty(self.descripcion, "descripcion")
        self.requisitos = self._require_non_empty(self.requisitos, "requisitos")

    @staticmethod
    def _require_non_empty(value: str, field_name: str) -> str:
        stripped = value.strip() if isinstance(value, str) else ""
        if not stripped:
            raise ServiceValidationError(
                f"{field_name} cannot be empty",
                field=field_name,
            )
        return stripped

    def inactivar(self) -> None:
        """Sets is_active to False. Preserves historical records (RN-02)."""
        self.is_active = False

    def activar(self) -> None:
        """Sets is_active to True."""
        self.is_active = True

    def cambiar_estado(self, is_active: bool) -> None:
        """Apply requested activation state using domain methods."""
        if is_active:
            self.activar()
        else:
            self.inactivar()

    def matches_name(self, name: str) -> bool:
        """Compare service names case-insensitively ignoring surrounding spaces."""
        return self.nombre.casefold() == name.strip().casefold()


class Shift(str, Enum):
    MORNING = "MAÑANA"
    AFTERNOON = "TARDE"

    @classmethod
    def from_start_time(cls, start_time: time) -> Shift:
        return cls.MORNING if start_time < time(12) else cls.AFTERNOON


class DayOfWeekEnum(str, Enum):
    """Days of the week for recurring doctor schedules."""

    MONDAY = "MONDAY"
    TUESDAY = "TUESDAY"
    WEDNESDAY = "WEDNESDAY"
    THURSDAY = "THURSDAY"
    FRIDAY = "FRIDAY"
    SATURDAY = "SATURDAY"
    SUNDAY = "SUNDAY"


@dataclass(slots=True)
class HorarioAtencion:
    """Represents a recurring weekly attention block with 15-minute slot invariants."""

    service_id: str
    doctor_id: uuid.UUID
    day_of_week: DayOfWeekEnum
    start_time: time
    end_time: time
    max_tokens: int
    id: str = field(default_factory=_generate_service_id)
    is_active: bool = True
    effective_from: date | None = None
    effective_until: date | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.day_of_week, DayOfWeekEnum):
            self.day_of_week = DayOfWeekEnum(self.day_of_week)

        self.service_id = self.service_id.strip() if isinstance(self.service_id, str) else ""
        if not self.service_id:
            raise ServiceValidationError("service_id cannot be empty", field="service_id")

        start_minutes = self.start_time.hour * 60 + self.start_time.minute
        end_minutes = self.end_time.hour * 60 + self.end_time.minute
        if end_minutes <= start_minutes:
            raise ServiceValidationError(
                "end_time must be strictly after start_time",
                field="end_time",
            )

        max_possible_slots = (end_minutes - start_minutes) // DEFAULT_SLOT_MINUTES
        if self.max_tokens <= 0 or self.max_tokens > max_possible_slots:
            raise CapacidadExcedidaError()

    def se_traslapa_con(self, otro: HorarioAtencion) -> bool:
        """Return True if two active schedule blocks overlap on the same weekday."""
        if not (self.is_active and otro.is_active):
            return False
        if self.day_of_week != otro.day_of_week:
            return False
        if (
            self.effective_until is not None and otro.effective_from is not None
            and self.effective_until <= otro.effective_from
        ) or (
            otro.effective_until is not None and self.effective_from is not None
            and otro.effective_until <= self.effective_from
        ):
            return False
        return self.start_time < otro.end_time and self.end_time > otro.start_time

    @staticmethod
    def validar_sin_traslape(
        existentes: Iterable[HorarioAtencion],
        nuevo_rango: HorarioAtencion,
    ) -> None:
        """Raise HorarioTraslapadoError if nuevo_rango overlaps any existing block."""
        for existing in existentes:
            if existing.id != nuevo_rango.id and existing.se_traslapa_con(nuevo_rango):
                raise HorarioTraslapadoError()


@dataclass(slots=True)
class AgendaDoctor:
    """Aggregate representing a doctor's weekly attention blocks without overlaps."""

    doctor_id: uuid.UUID
    service_id: str
    schedules: List[HorarioAtencion] = field(default_factory=list)

    def __post_init__(self) -> None:
        validated: List[HorarioAtencion] = []
        for block in self.schedules:
            HorarioAtencion.validar_sin_traslape(validated, block)
            validated.append(block)

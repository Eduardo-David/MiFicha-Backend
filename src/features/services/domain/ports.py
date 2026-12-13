"""Ports (abstract interfaces) for the Medical Services bounded context.

Infrastructure adapters must implement these interfaces.
Zero external dependencies: only Python standard library.
"""

from __future__ import annotations

import abc
import uuid
from datetime import date
from typing import List, Optional

from .models import DayOfWeekEnum, HorarioAtencion, ServicioMedico


class IServiceRepository(abc.ABC):
    """Port for ServicioMedico persistence operations.

    Notice there is intentionally no physical delete method, enforcing RN-02.
    """

    @abc.abstractmethod
    def save(self, service: ServicioMedico) -> None:
        """Persist or update a ServicioMedico entity."""
        raise NotImplementedError

    @abc.abstractmethod
    def find_by_id(self, service_id: str) -> Optional[ServicioMedico]:
        """Find a medical service by its identifier."""
        raise NotImplementedError

    def lock_by_id(self, service_id: str) -> Optional[ServicioMedico]:
        return self.find_by_id(service_id)

    @abc.abstractmethod
    def find_by_name_insensitive(self, nombre: str) -> Optional[ServicioMedico]:
        """Find a medical service by name (case-insensitive)."""
        raise NotImplementedError

    @abc.abstractmethod
    def list_all(self, active_only: bool = False) -> List[ServicioMedico]:
        """Return all services, or only active ones when active_only is True."""
        raise NotImplementedError


class IScheduleRepository(abc.ABC):
    """Port for HorarioAtencion persistence and lookup (CU-06 / B-005)."""

    @abc.abstractmethod
    def get_by_doctor(self, doctor_id: uuid.UUID) -> List[HorarioAtencion]:
        """Return all active schedule blocks configured for doctor_id."""
        raise NotImplementedError

    @abc.abstractmethod
    def get_for_doctor_and_day(
        self,
        doctor_id: uuid.UUID,
        day_of_week: DayOfWeekEnum,
    ) -> List[HorarioAtencion]:
        """Return active schedule blocks for doctor_id on a given weekday."""
        raise NotImplementedError

    @abc.abstractmethod
    def save_many(self, schedules: List[HorarioAtencion]) -> None:
        """Persist new or updated doctor schedule blocks."""
        raise NotImplementedError


class IActiveReservationChecker(abc.ABC):
    """Port to verify whether a doctor has active EN_ESPERA tokens on a weekday."""

    def lock_service(self, service_id: str) -> None:
        """Coordinate schedule mutations with reservations."""

    def blocks_schedule_change(self, block: HorarioAtencion, from_date: date) -> bool:
        return self.has_active_reservations(block.doctor_id, block.day_of_week)

    @abc.abstractmethod
    def has_active_reservations(
        self,
        doctor_id: uuid.UUID,
        day_of_week: Optional[DayOfWeekEnum] = None,
    ) -> bool:
        """Return True if active EN_ESPERA reservations exist for the doctor/day."""
        raise NotImplementedError

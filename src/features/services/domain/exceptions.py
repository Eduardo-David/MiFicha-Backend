"""Domain exceptions for Medical Services and Specialties."""

from __future__ import annotations

from typing import Optional


class ServiceDomainException(Exception):
    """Base exception for all medical service domain errors."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ServiceValidationError(ServiceDomainException):
    """Raised when medical service attributes violate domain invariants."""

    def __init__(self, message: str, field: Optional[str] = None) -> None:
        super().__init__(message)
        self.field = field


class DuplicateServiceError(ServiceDomainException):
    """Raised when a service with the same name already exists (Exception E1)."""

    def __init__(self, message: str = "El servicio ya se encuentra registrado") -> None:
        super().__init__(message)


class ScheduleBlockNotFoundError(Exception):
    """An edit references a block outside the doctor's service."""


class ServiceNotFoundError(ServiceDomainException):
    """Raised when a requested medical service does not exist."""

    def __init__(self, message: str = "Servicio medico no encontrado") -> None:
        super().__init__(message)


class HorarioTraslapadoError(ServiceDomainException):
    """Raised when two schedule blocks for the same doctor and day overlap."""

    def __init__(
        self,
        message: str = "El rango de horario ingresado se traslapa con una agenda existente",
    ) -> None:
        super().__init__(message)


class CapacidadExcedidaError(ServiceDomainException):
    """Raised when max_tokens exceeds available 15-minute slots in the range."""

    def __init__(
        self,
        message: str = "El número de cupos excede la capacidad del rango horario configurado",
    ) -> None:
        super().__init__(message)


class AgendaConReservasError(ServiceDomainException):
    """An existing dated reservation or adjustment prevents a schedule edit."""

    def __init__(
        self, doctor_id: str, schedule_id: str, target_date: str, reason: str,
    ) -> None:
        message = (
            "No es posible modificar el bloque porque tiene fichas reservadas activas"
            if reason == "active_reservations"
            else "No es posible modificar el bloque porque tiene un ajuste de disponibilidad para esa fecha"
        )
        self.detail = {
            "message": message,
            "doctor_id": doctor_id,
            "schedule_id": schedule_id,
            "target_date": target_date,
            "reason": reason,
        }
        super().__init__(message)


class UnauthorizedScheduleModificationError(ServiceDomainException):
    """Raised when a doctor attempts to modify another doctor's schedule."""

    def __init__(
        self,
        message: str = "No tiene autorización para modificar la agenda de este médico",
    ) -> None:
        super().__init__(message)

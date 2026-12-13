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
    """Raised when modifying/shrinking a schedule that has active EN_ESPERA tokens."""

    def __init__(
        self,
        message: str = (
            "No es posible modificar o reducir la agenda porque existen fichas "
            "reservadas activas en este horario"
        ),
    ) -> None:
        super().__init__(message)


class UnauthorizedScheduleModificationError(ServiceDomainException):
    """Raised when a doctor attempts to modify another doctor's schedule."""

    def __init__(
        self,
        message: str = "No tiene autorización para modificar la agenda de este médico",
    ) -> None:
        super().__init__(message)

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


class ServiceNotFoundError(ServiceDomainException):
    """Raised when a requested medical service does not exist."""

    def __init__(self, message: str = "Servicio medico no encontrado") -> None:
        super().__init__(message)

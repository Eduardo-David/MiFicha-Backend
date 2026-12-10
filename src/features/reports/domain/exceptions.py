"""Pure domain exceptions for Management Statistics & Executive Reports (CU-12 / B-011)."""

from __future__ import annotations


class ReportsDomainException(Exception):
    """Base exception for management reports domain errors."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class InvalidDateRangeError(ReportsDomainException):
    """Raised when start_date is strictly after end_date."""

    def __init__(
        self,
        message: str = "La fecha de inicio no puede ser posterior a la fecha de fin",
    ) -> None:
        super().__init__(message)


class UnsupportedExportFormatError(ReportsDomainException):
    """Raised when an unsupported report export format is requested."""

    def __init__(
        self,
        message: str = "Formato de exportación no soportado. Solo se admite xlsx",
    ) -> None:
        super().__init__(message)


class InsufficientTrainingHistoryError(ReportsDomainException):
    """There are no called tokens to train on."""

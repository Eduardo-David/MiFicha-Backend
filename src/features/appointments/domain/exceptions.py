"""Domain exceptions for Medical Appointments and Virtual Queue."""

from __future__ import annotations


class AppointmentDomainException(Exception):
    """Base exception for all appointment domain errors."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class AppointmentValidationError(AppointmentDomainException):
    """Raised when appointment invariants fail validation."""


class PacienteSancionadoError(AppointmentDomainException):
    """Raised when a patient has an active 48h suspension (RN-04 / Exception E1)."""

    def __init__(self, expiration_timestamp: str) -> None:
        message = (
            "Su cuenta tiene una suspensión activa por inasistencia previa. "
            f"Podrá reservar a partir de {expiration_timestamp}"
        )
        super().__init__(message)
        self.expiration_timestamp = expiration_timestamp


class FichaActivaDuplicadaError(AppointmentDomainException):
    """Raised when patient already has an EN_ESPERA token in the specialty (RN-03 / E2)."""

    def __init__(self, token_number: int = None, message: str = None) -> None:
        if message is None:
            if token_number is not None:
                message = (f"Ya tiene un turno pendiente (número de ficha {token_number}) "
                          "en esta especialidad. Debe concluirlo o cancelarlo antes de pedir otro")
            else:
                message = ("Ya tiene un turno pendiente en esta especialidad. "
                          "Debe concluirlo o cancelarlo antes de pedir otro")
        super().__init__(message)
        self.token_number = token_number


class CallOutsideScheduleError(AppointmentDomainException):
    """The patient can only be called during the booked block."""


class HorarioFechaNoDisponibleError(AppointmentDomainException):
    """A dated slot is closed or does not match the requested schedule."""


class CuposAgotadosError(AppointmentDomainException):
    """Raised when daily quota for the service/doctor/date is full (Exception E3)."""

    def __init__(
        self,
        message: str = "Cupos agotados para la fecha seleccionada",
    ) -> None:
        super().__init__(message)


class ServicioNoDisponibleError(AppointmentDomainException):
    """Raised when the requested medical service does not exist or is inactive."""

    def __init__(
        self,
        message: str = "Servicio médico no encontrado o inactivo",
    ) -> None:
        super().__init__(message)


class DoctorNoDisponibleError(AppointmentDomainException):
    """Raised when the requested doctor does not exist or is inactive."""

    def __init__(
        self,
        message: str = "Médico no encontrado o inactivo",
    ) -> None:
        super().__init__(message)


class TokenNoEncontradoError(AppointmentDomainException):
    """Raised when a requested medical token does not exist."""

    def __init__(self, message: str = "Ficha médica no encontrada") -> None:
        super().__init__(message)


class TokenNoPerteneceAlUsuarioError(AppointmentDomainException):
    """Raised when a patient tries to cancel another user's token."""

    def __init__(
        self,
        message: str = "No tiene autorización para cancelar esta ficha",
    ) -> None:
        super().__init__(message)


class TokenModificationForbiddenError(AppointmentDomainException):
    """Raised when a patient tries to configure alerts on another user's token."""

    def __init__(
        self,
        message: str = "No tiene autorización para modificar esta ficha",
    ) -> None:
        super().__init__(message)


class CancelacionExtemporaneaError(AppointmentDomainException):
    """Raised when patient is next in line (position <= 1) and tries to cancel (E1)."""

    def __init__(
        self,
        message: str = (
            "No es posible cancelar cuando su turno es el siguiente. "
            "Debe presentarse a la consulta"
        ),
    ) -> None:
        super().__init__(message)


class TokenEstadoInvalidoError(AppointmentDomainException):
    """Raised when cancelling a token that is not in EN_ESPERA state."""

    def __init__(
        self,
        message: str = "La ficha ya se encuentra cancelada o finalizada",
    ) -> None:
        super().__init__(message)


class FichaInactivaError(AppointmentDomainException):
    """Raised when configuring proximity alerts on a non-EN_ESPERA token."""

    def __init__(
        self,
        message: str = "La ficha no se encuentra activa para configurar alertas",
    ) -> None:
        super().__init__(message)


class UmbralAlertaInvalidoError(AppointmentDomainException):
    """Raised when proximity alert threshold is outside {2, 3, 5}."""

    def __init__(
        self,
        message: str = "El umbral de alerta debe ser de 2, 3 o 5 turnos previos",
    ) -> None:
        super().__init__(message)


class ToleranciaNoExpiradaError(AppointmentDomainException):
    """Raised when marking absence before 10-minute tolerance window expires (RN-06)."""

    def __init__(
        self,
        message: str = (
            "No han transcurrido los 10 minutos de tolerancia reglamentarios "
            "para marcar inasistencia"
        ),
    ) -> None:
        super().__init__(message)


class TransicionEstadoInvalidaError(AppointmentDomainException):
    """Raised when attempting an invalid token consultation state transition."""

    def __init__(
        self,
        message: str = "Transición de estado no permitida para la ficha",
    ) -> None:
        super().__init__(message)


class ConsultationForbiddenError(AppointmentDomainException):
    """Raised when a user lacks doctor ownership to manage a consultation token."""

    def __init__(
        self,
        message: str = "No tiene autorización para gestionar esta consulta",
    ) -> None:
        super().__init__(message)


class DuplicateSanctionEventError(AppointmentDomainException):
    """Raised when persisting a duplicate sanction for the same appointment_id."""

    def __init__(
        self,
        message: str = "La sanción para esta cita ya fue procesada",
    ) -> None:
        super().__init__(message)


class FaltaEvidenciaDocumentalError(AppointmentDomainException):
    """Raised when an appeal is submitted without mandatory documentary evidence (RN-08)."""

    def __init__(
        self,
        message: str = (
            "Es obligatorio adjuntar un archivo de comprobante o evidencia médica "
            "para procesar la impugnación"
        ),
    ) -> None:
        super().__init__(message)


class SancionNoImpugnableError(AppointmentDomainException):
    """Raised when the target sanction does not exist or is no longer active."""

    def __init__(
        self,
        message: str = "No posee una sanción activa en curso para impugnar",
    ) -> None:
        super().__init__(message)


class SanctionAppealForbiddenError(AppointmentDomainException):
    """Raised when a patient tries to appeal another user's sanction."""

    def __init__(
        self,
        message: str = "No tiene autorización para impugnar esta sanción",
    ) -> None:
        super().__init__(message)


class ImpugnacionDuplicadaError(AppointmentDomainException):
    """Raised when a pending appeal already exists for the target sanction."""

    def __init__(
        self,
        message: str = (
            "Ya existe una solicitud de impugnación pendiente para esta sanción"
        ),
    ) -> None:
        super().__init__(message)


class EvidenciaDemasiadoGrandeError(AppointmentDomainException):
    """Raised when the appeal attachment exceeds the size limit."""

    def __init__(self) -> None:
        super().__init__("El archivo de evidencia supera el límite de 10 MiB")


class AppealNotFoundError(AppointmentDomainException):
    """Raised when an appeal record cannot be found."""

    def __init__(self, message: str = "Impugnación no encontrada") -> None:
        super().__init__(message)


class AppealAlreadyResolvedError(AppointmentDomainException):
    """Raised when resolving an appeal not in PENDIENTE_DE_REVISION state."""

    def __init__(
        self,
        message: str = "La solicitud de impugnación ya ha sido resuelta previamente",
    ) -> None:
        super().__init__(message)


class RejectionReasonRequiredError(AppointmentDomainException):
    """Raised when rejecting an appeal without an explicit written reason."""

    def __init__(
        self,
        message: str = (
            "Se requiere especificar un motivo explícito para rechazar la impugnación"
        ),
    ) -> None:
        super().__init__(message)

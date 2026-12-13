"""Pure domain entities for Medical Appointments and Virtual Queue.

Zero external dependencies: only Python standard library.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from typing import Optional

from .events import InasistenciaRegistradaEvent
from .exceptions import (
    AppealAlreadyResolvedError,
    AppointmentValidationError,
    CancelacionExtemporaneaError,
    FaltaEvidenciaDocumentalError,
    FichaInactivaError,
    RejectionReasonRequiredError,
    TokenEstadoInvalidoError,
    ToleranciaNoExpiradaError,
    TransicionEstadoInvalidaError,
    UmbralAlertaInvalidoError,
)

DEFAULT_CONSULTATION_MINUTES: int = 15
DEFAULT_DAILY_QUOTA: int = 16
TOLERANCE_MINUTES: int = 10
SANCTION_HOURS: int = 48
ALLOWED_ALERT_THRESHOLDS = frozenset({2, 3, 5})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class EstadoFicha(str, Enum):
    """Lifecycle states of a medical appointment token."""

    EN_ESPERA = "EN_ESPERA"
    ATENDIENDO = "ATENDIENDO"
    ATENDIDO = "ATENDIDO"
    NO_ATENDIDO = "NO_ATENDIDO"
    CANCELADA_POR_USUARIO = "CANCELADA_POR_USUARIO"


@dataclass(slots=True)
class SancionPaciente:
    """Represents a 48-hour non-attendance suspension on a patient account (RN-04)."""

    paciente_id: uuid.UUID
    start_time: datetime
    expires_at: datetime
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    appointment_id: Optional[uuid.UUID] = None
    is_active: bool = True
    created_at: datetime = field(default_factory=_utc_now)

    def esta_activa(self, current_time: Optional[datetime] = None) -> bool:
        """Return True when the sanction is logically active and not expired."""
        if not self.is_active:
            return False
        now = _normalize_utc(current_time) if current_time is not None else _utc_now()
        return _normalize_utc(self.expires_at) > now

    def remaining_hours(self, current_time: Optional[datetime] = None) -> float:
        """Compute remaining suspension duration in hours."""
        if not self.esta_activa(current_time):
            return 0.0
        now = _normalize_utc(current_time) if current_time is not None else _utc_now()
        delta = _normalize_utc(self.expires_at) - now
        return round(max(0.0, delta.total_seconds() / 3600.0), 2)

    @classmethod
    def registrar_inasistencia(
        cls,
        paciente_id: uuid.UUID,
        appointment_id: uuid.UUID,
        timestamp: datetime,
        active_sanction: Optional[SancionPaciente] = None,
    ) -> tuple[SancionPaciente, bool]:
        """Create a 48-hour sanction, additively extending active_sanction if present."""
        ts = _normalize_utc(timestamp)
        if active_sanction is not None and active_sanction.esta_activa(ts):
            start_time = _normalize_utc(active_sanction.start_time)
            expires_at = _normalize_utc(active_sanction.expires_at) + timedelta(
                hours=SANCTION_HOURS
            )
            is_extension = True
        else:
            start_time = ts
            expires_at = ts + timedelta(hours=SANCTION_HOURS)
            is_extension = False

        sanction = cls(
            paciente_id=paciente_id,
            appointment_id=appointment_id,
            start_time=start_time,
            expires_at=expires_at,
            is_active=True,
            created_at=ts,
        )
        return sanction, is_extension

    def revocar(self, current_time: Optional[datetime] = None) -> None:
        """Immediately deactivate sanction upon approved admin appeal (CU-10)."""
        now = _normalize_utc(current_time) if current_time is not None else _utc_now()
        self.expires_at = now
        self.is_active = False


@dataclass(slots=True)
class FichaMedica:
    """Represents a sequential medical appointment token in the virtual queue."""

    paciente_id: uuid.UUID
    service_id: str
    doctor_id: uuid.UUID
    target_date: date
    token_number: int
    estimated_time: datetime
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    estado: EstadoFicha = EstadoFicha.EN_ESPERA
    schedule_id: Optional[str] = None
    turno: Optional[str] = None
    reagendado: bool = False
    rescheduled_at: Optional[datetime] = None
    umbral_alerta: Optional[int] = None
    alerta_enviada: bool = False
    called_at: Optional[datetime] = None
    tolerance_expires_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)

    def __post_init__(self) -> None:
        if not self.service_id or not self.service_id.strip():
            raise AppointmentValidationError("service_id cannot be empty")
        self.service_id = self.service_id.strip()
        if self.token_number < 1:
            raise AppointmentValidationError("token_number must be >= 1")

    @staticmethod
    def calculate_estimated_time(
        target_date: date,
        service_start_time: time,
        correlative_number: int,
        consultation_minutes: int = DEFAULT_CONSULTATION_MINUTES,
    ) -> datetime:
        """Compute Estimated Time = Start Time + (Correlative - 1) * 15 min."""
        if correlative_number < 1:
            raise AppointmentValidationError("correlative_number must be >= 1")
        base_dt = datetime.combine(target_date, service_start_time, tzinfo=timezone.utc)
        return base_dt + timedelta(minutes=(correlative_number - 1) * consultation_minutes)

    @staticmethod
    def es_cancelable(posicion_actual_cola: int) -> bool:
        """Return True when at least 2 patients remain ahead (RN-05)."""
        return posicion_actual_cola >= 2

    def cancelar(self, posicion_actual_cola: int) -> None:
        """Logically cancel a waiting token enforcing RN-05 advance notice."""
        if self.estado != EstadoFicha.EN_ESPERA:
            raise TokenEstadoInvalidoError()
        if not self.es_cancelable(posicion_actual_cola):
            raise CancelacionExtemporaneaError()
        self.estado = EstadoFicha.CANCELADA_POR_USUARIO
        self.updated_at = _utc_now()

    def configurar_alerta(
        self,
        threshold_tokens: int,
        current_position: int,
    ) -> bool:
        """Configure proximity alert threshold and return True if triggered immediately."""
        if self.estado != EstadoFicha.EN_ESPERA:
            raise FichaInactivaError()
        if threshold_tokens not in ALLOWED_ALERT_THRESHOLDS:
            raise UmbralAlertaInvalidoError()
        self.umbral_alerta = threshold_tokens
        self.updated_at = _utc_now()
        return self.evaluar_disparo_alerta(current_position)

    def evaluar_disparo_alerta(self, current_position: int) -> bool:
        """Evaluate idempotent proximity alert trigger when queue shifts."""
        if (
            self.estado != EstadoFicha.EN_ESPERA
            or self.umbral_alerta is None
            or self.alerta_enviada
        ):
            return False
        if current_position <= self.umbral_alerta:
            self.alerta_enviada = True
            self.updated_at = _utc_now()
            return True
        return False

    def llamar(self, current_time: Optional[datetime] = None) -> None:
        """Transition token EN_ESPERA -> ATENDIENDO and set 10-min tolerance window."""
        if self.estado != EstadoFicha.EN_ESPERA:
            raise TransicionEstadoInvalidaError()
        now = _normalize_utc(current_time) if current_time is not None else _utc_now()
        self.estado = EstadoFicha.ATENDIENDO
        self.called_at = now
        self.tolerance_expires_at = now + timedelta(minutes=TOLERANCE_MINUTES)
        self.updated_at = now

    def finalizar_atencion(self, current_time: Optional[datetime] = None) -> None:
        """Transition token ATENDIENDO -> ATENDIDO upon completed consultation."""
        if self.estado != EstadoFicha.ATENDIENDO:
            raise TransicionEstadoInvalidaError()
        now = _normalize_utc(current_time) if current_time is not None else _utc_now()
        self.estado = EstadoFicha.ATENDIDO
        self.completed_at = now
        self.updated_at = now

    def marcar_no_atendido(
        self,
        current_time: Optional[datetime] = None,
    ) -> InasistenciaRegistradaEvent:
        """Transition ATENDIENDO -> NO_ATENDIDO after RN-06 10-minute tolerance expires."""
        if self.estado != EstadoFicha.ATENDIENDO or self.tolerance_expires_at is None:
            raise TransicionEstadoInvalidaError()
        now = _normalize_utc(current_time) if current_time is not None else _utc_now()
        if now < _normalize_utc(self.tolerance_expires_at):
            raise ToleranciaNoExpiradaError()
        self.estado = EstadoFicha.NO_ATENDIDO
        self.completed_at = now
        self.updated_at = now
        return InasistenciaRegistradaEvent(
            paciente_id=self.paciente_id,
            appointment_id=self.id,
            timestamp=now,
        )


class EstadoImpugnacion(str, Enum):
    """Review states for a patient sanction appeal (CU-09 / CU-10)."""

    PENDIENTE_DE_REVISION = "PENDIENTE_DE_REVISION"
    APROBADA = "APROBADA"
    RECHAZADA = "RECHAZADA"


class DecisionImpugnacion(str, Enum):
    """Administrator resolution decisions for sanction appeals."""

    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


@dataclass(slots=True)
class ImpugnacionSancion:
    """Represents a formal patient appeal against an attendance sanction."""

    sancion_id: uuid.UUID
    paciente_id: uuid.UUID
    motivo: str
    evidencia_url: str
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    estado: EstadoImpugnacion = EstadoImpugnacion.PENDIENTE_DE_REVISION
    motivo_rechazo: Optional[str] = None
    resolved_at: Optional[datetime] = None
    created_at: datetime = field(default_factory=_utc_now)

    @classmethod
    def crear(
        cls,
        sancion_id: uuid.UUID,
        paciente_id: uuid.UUID,
        motivo: str,
        evidencia_url: str,
        created_at: Optional[datetime] = None,
    ) -> ImpugnacionSancion:
        """Validate RN-08 mandatory evidence and justification length before creation."""
        clean_evidence = evidencia_url.strip() if isinstance(evidencia_url, str) else ""
        if not clean_evidence:
            raise FaltaEvidenciaDocumentalError()
        if len(clean_evidence) > 512:
            raise AppointmentValidationError("La URL de evidencia supera los 512 caracteres")

        clean_motivo = motivo.strip() if isinstance(motivo, str) else ""
        if len(clean_motivo) < 10:
            raise AppointmentValidationError(
                "El motivo de la impugnación debe tener al menos 10 caracteres"
            )

        return cls(
            sancion_id=sancion_id,
            paciente_id=paciente_id,
            motivo=clean_motivo,
            evidencia_url=clean_evidence,
            estado=EstadoImpugnacion.PENDIENTE_DE_REVISION,
            created_at=_normalize_utc(created_at) if created_at is not None else _utc_now(),
        )

    def resolver(
        self,
        decision: str | DecisionImpugnacion,
        rejection_reason: Optional[str] = None,
        current_time: Optional[datetime] = None,
    ) -> None:
        """Transition appeal state strictly once from PENDIENTE_DE_REVISION."""
        if self.estado != EstadoImpugnacion.PENDIENTE_DE_REVISION:
            raise AppealAlreadyResolvedError()

        try:
            parsed = (
                decision
                if isinstance(decision, DecisionImpugnacion)
                else DecisionImpugnacion(decision)
            )
        except ValueError as exc:
            raise AppointmentValidationError("Decisión de impugnación inválida") from exc

        now = _normalize_utc(current_time) if current_time is not None else _utc_now()
        if parsed == DecisionImpugnacion.APPROVED:
            self.estado = EstadoImpugnacion.APROBADA
            self.motivo_rechazo = None
            self.resolved_at = now
            return

        clean_reason = (
            rejection_reason.strip() if isinstance(rejection_reason, str) else ""
        )
        if len(clean_reason) < 10:
            raise RejectionReasonRequiredError()
        self.estado = EstadoImpugnacion.RECHAZADA
        self.motivo_rechazo = clean_reason
        self.resolved_at = now

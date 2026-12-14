"""Ports (abstract interfaces) for the Medical Appointments bounded context."""

from __future__ import annotations

import abc
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import List, Optional

from .events import InasistenciaRegistradaEvent
from .models import FichaMedica, ImpugnacionSancion, SancionPaciente


@dataclass(frozen=True, slots=True)
class QueueSnapshot:
    """Point-in-time metrics for a medical service virtual queue."""

    service_id: str
    current_serving_number: int
    total_tokens_issued: int
    tokens_in_line: int


class ITokenRepository(abc.ABC):
    """Port for FichaMedica persistence and atomic sequential allocation."""

    @abc.abstractmethod
    def save(self, token: FichaMedica) -> None:
        """Persist or update a medical token entity."""
        raise NotImplementedError

    @abc.abstractmethod
    def find_by_id(self, token_id: uuid.UUID) -> Optional[FichaMedica]:
        """Find a medical token by its UUID."""
        raise NotImplementedError

    @abc.abstractmethod
    def find_active_by_patient_and_service(
        self,
        paciente_id: uuid.UUID,
        service_id: str,
    ) -> Optional[FichaMedica]:
        """Find an EN_ESPERA token for a patient in a given specialty (RN-03)."""
        raise NotImplementedError

    def validate_call_window(self, token: FichaMedica, current_time: Optional[datetime]) -> None:
        """Check that the current local time is in the booked schedule."""

    def lock_service(self, service_id: str) -> None:
        """Serialize changes to dated capacity and reservations for a service."""

    @abc.abstractmethod
    def acquire_next_token_number(
        self,
        service_id: str,
        doctor_id: uuid.UUID,
        target_date: date,
        max_quota: int,
    ) -> int:
        """Atomically lock the daily queue and allocate the next gapless number.

        Raises:
            CuposAgotadosError: When active tokens have reached max_quota.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def count_tokens_ahead(self, token: FichaMedica) -> int:
        """Count EN_ESPERA tokens ahead of the given token in its queue."""
        raise NotImplementedError

    @abc.abstractmethod
    def get_queue_snapshot(
        self,
        service_id: str,
        target_date: date,
    ) -> QueueSnapshot:
        """Compute current serving number, total issued, and waiting line count."""
        raise NotImplementedError

    @abc.abstractmethod
    def find_pending_alert_tokens(
        self,
        service_id: str,
        target_date: date,
    ) -> List[FichaMedica]:
        """Return EN_ESPERA tokens with configured threshold and alerta_enviada=False."""
        raise NotImplementedError


class ISanctionRepository(abc.ABC):
    """Port for patient suspension persistence and lookup (RN-04)."""

    @abc.abstractmethod
    def find_active_for_patient(
        self,
        paciente_id: uuid.UUID,
        current_time: Optional[datetime] = None,
    ) -> Optional[SancionPaciente]:
        """Return the active sanction for a patient if one exists."""
        raise NotImplementedError

    @abc.abstractmethod
    def find_by_id(self, sanction_id: uuid.UUID) -> Optional[SancionPaciente]:
        """Find a sanction record by its UUID."""
        raise NotImplementedError

    @abc.abstractmethod
    def find_by_appointment_id(
        self,
        appointment_id: uuid.UUID,
    ) -> Optional[SancionPaciente]:
        """Return existing sanction associated with appointment_id (idempotency)."""
        raise NotImplementedError

    @abc.abstractmethod
    def save(self, sanction: SancionPaciente) -> None:
        """Persist or update a patient sanction."""
        raise NotImplementedError


class IQueueNotifier(abc.ABC):
    """Port for broadcasting real-time queue updates to subscribed clients."""

    @abc.abstractmethod
    def notify_queue_updated(
        self,
        service_id: str,
        current_serving_number: int,
        total_tokens_issued: int,
    ) -> None:
        """Broadcast QUEUE_UPDATED payload to subscribers of service_id."""
        raise NotImplementedError


class IPushNotificationService(abc.ABC):
    """Port for sending push notifications to registered mobile devices."""

    @abc.abstractmethod
    async def send_proximity_alert(
        self,
        device_token: str,
        token_number: int,
        tokens_remaining: int,
    ) -> bool:
        """Send an audible proximity alert to the patient's active device."""
        raise NotImplementedError

    @abc.abstractmethod
    async def send_push_notification(
        self,
        device_token: str,
        title: str,
        body: str,
        sound: str = "alert_sound.mp3",
    ) -> bool:
        """Send a generic push notification to the patient's active device."""
        raise NotImplementedError


class IDeviceLookupPort(abc.ABC):
    """Port for resolving a patient's active device token / ANDROID_ID."""

    @abc.abstractmethod
    def get_device_token(self, paciente_id: uuid.UUID) -> Optional[str]:
        """Return registered hardware push token for paciente_id, if any."""
        raise NotImplementedError


class IAbsenceEventPublisher(abc.ABC):
    """Port for decoupled publishing of InasistenciaRegistradaEvent (RN-07)."""

    @abc.abstractmethod
    async def publish_absence(self, event: InasistenciaRegistradaEvent) -> None:
        """Publish an unexcused absence event for asynchronous sanction processing."""
        raise NotImplementedError


class IMediaStorageService(abc.ABC):
    """Port for persisting patient appeal documentary evidence (RN-08)."""

    @abc.abstractmethod
    def save_file(
        self,
        file_content: bytes,
        filename: str,
        content_type: str,
    ) -> str:
        """Validate and persist file bytes, returning stored URL/path."""
        raise NotImplementedError


class IAppealRepository(abc.ABC):
    def list_patient_names(self, patient_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
        return {}

    """Port for ImpugnacionSancion persistence and admin review queries."""

    @abc.abstractmethod
    def save(self, appeal: ImpugnacionSancion) -> None:
        """Persist or update an appeal entity."""
        raise NotImplementedError

    @abc.abstractmethod
    def find_by_id(self, appeal_id: uuid.UUID) -> Optional[ImpugnacionSancion]:
        """Find an appeal by its UUID."""
        raise NotImplementedError

    @abc.abstractmethod
    def find_pending_by_sanction(
        self,
        sancion_id: uuid.UUID,
    ) -> Optional[ImpugnacionSancion]:
        """Find an open PENDIENTE_DE_REVISION appeal for sancion_id."""
        raise NotImplementedError

    def list_history(self, estado: Optional[EstadoImpugnacion]) -> List[ImpugnacionSancion]:
        """List stored appeals, optionally limited to a resolution state."""
        raise NotImplementedError

    @abc.abstractmethod
    def list_pending(self) -> List[ImpugnacionSancion]:
        """Return all appeals awaiting administrator review."""
        raise NotImplementedError

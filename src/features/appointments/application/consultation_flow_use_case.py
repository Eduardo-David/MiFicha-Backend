"""Doctor Consultation Flow & Attendance State Transitions Use Cases (CU-07 / B-006)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from src.features.appointments.application.handlers.check_alerts_handler import (
    CheckProximityAlertsHandler,
)
from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.exceptions import (
    ConsultationForbiddenError,
    TokenNoEncontradoError,
)
from src.features.appointments.domain.models import EstadoFicha, FichaMedica
from src.features.appointments.domain.ports import (
    IAbsenceEventPublisher,
    IQueueNotifier,
    ITokenRepository,
)


class ConsultationFlowUseCase:
    """Manage call, completion, and 10-min tolerance absence flow for doctor tokens."""

    def __init__(
        self,
        uow: IAppointmentUnitOfWork,
        token_repo: ITokenRepository,
        queue_notifier: IQueueNotifier,
        absence_publisher: Optional[IAbsenceEventPublisher] = None,
        alerts_handler: Optional[CheckProximityAlertsHandler] = None,
    ) -> None:
        self.uow = uow
        self.token_repo = token_repo
        self.queue_notifier = queue_notifier
        self.absence_publisher = absence_publisher
        self.alerts_handler = alerts_handler

    def _load_authorized_token(
        self,
        token_id: uuid.UUID,
        caller_id: uuid.UUID,
        caller_role: str,
    ) -> FichaMedica:
        if caller_role != "doctor":
            raise ConsultationForbiddenError()
        token = self.token_repo.find_by_id(token_id)
        if token is None:
            raise TokenNoEncontradoError()
        if token.doctor_id != caller_id:
            raise ConsultationForbiddenError()
        return token

    def _broadcast_queue(self, token: FichaMedica) -> None:
        snapshot = self.token_repo.get_queue_snapshot(
            service_id=token.service_id,
            target_date=token.target_date,
        )
        self.queue_notifier.notify_queue_updated(
            service_id=token.service_id,
            current_serving_number=snapshot.current_serving_number,
            total_tokens_issued=snapshot.total_tokens_issued,
        )

    async def call_patient(
        self,
        token_id: uuid.UUID,
        caller_id: uuid.UUID,
        caller_role: str,
        current_time: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Transition token EN_ESPERA -> ATENDIENDO with 10-minute tolerance window."""
        token = self._load_authorized_token(token_id, caller_id, caller_role)
        if token.estado == EstadoFicha.EN_ESPERA:
            self.token_repo.validate_call_window(token, current_time)
        token.llamar(current_time=current_time)

        with self.uow:
            self.token_repo.save(token)
            self.uow.commit()

        self._broadcast_queue(token)
        if self.alerts_handler is not None:
            await self.alerts_handler.handle_queue_updated_async(
                service_id=token.service_id,
                target_date=token.target_date,
            )

        return {
            "token_id": token.id,
            "status": token.estado.value,
            "called_at": token.called_at,
            "tolerance_expires_at": token.tolerance_expires_at,
        }

    async def complete_consultation(
        self,
        token_id: uuid.UUID,
        caller_id: uuid.UUID,
        caller_role: str,
        current_time: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Transition token ATENDIENDO -> ATENDIDO and broadcast queue update."""
        token = self._load_authorized_token(token_id, caller_id, caller_role)
        token.finalizar_atencion(current_time=current_time)

        with self.uow:
            self.token_repo.save(token)
            self.uow.commit()

        self._broadcast_queue(token)
        if self.alerts_handler is not None:
            await self.alerts_handler.handle_queue_updated_async(
                service_id=token.service_id,
                target_date=token.target_date,
            )

        return {
            "token_id": token.id,
            "status": token.estado.value,
            "completed_at": token.completed_at,
        }

    async def mark_absent(
        self,
        token_id: uuid.UUID,
        caller_id: uuid.UUID,
        caller_role: str,
        current_time: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Transition ATENDIENDO -> NO_ATENDIDO after RN-06 tolerance and emit event."""
        token = self._load_authorized_token(token_id, caller_id, caller_role)
        event = token.marcar_no_atendido(current_time=current_time)

        with self.uow:
            self.token_repo.save(token)
            self.uow.commit()

        self._broadcast_queue(token)
        if self.alerts_handler is not None:
            await self.alerts_handler.handle_queue_updated_async(
                service_id=token.service_id,
                target_date=token.target_date,
            )

        if self.absence_publisher is not None:
            await self.absence_publisher.publish_absence(event)

        return {
            "token_id": token.id,
            "status": token.estado.value,
            "event_emitted": "InasistenciaRegistradaEvent",
        }

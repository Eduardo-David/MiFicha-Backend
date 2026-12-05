"""Voluntary Medical Token Cancellation Use Case (CU-04 / B-003)."""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from src.features.appointments.application.handlers.check_alerts_handler import (
    CheckProximityAlertsHandler,
)
from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.exceptions import (
    TokenNoEncontradoError,
    TokenNoPerteneceAlUsuarioError,
)
from src.features.appointments.domain.ports import IQueueNotifier, ITokenRepository


class CancelTokenUseCase:
    """Logically cancel a patient's waiting token enforcing RN-05 and queue sync."""

    def __init__(
        self,
        uow: IAppointmentUnitOfWork,
        token_repo: ITokenRepository,
        queue_notifier: IQueueNotifier,
        alerts_handler: Optional[CheckProximityAlertsHandler] = None,
    ) -> None:
        self.uow = uow
        self.token_repo = token_repo
        self.queue_notifier = queue_notifier
        self.alerts_handler = alerts_handler

    def execute(
        self,
        token_id: uuid.UUID,
        paciente_id: uuid.UUID,
    ) -> Dict[str, Any]:
        """Cancel token if owned by patient, EN_ESPERA, and >= 2 ahead in queue."""
        token = self.token_repo.find_by_id(token_id)
        if token is None:
            raise TokenNoEncontradoError()

        if token.paciente_id != paciente_id:
            raise TokenNoPerteneceAlUsuarioError()

        posicion_actual_cola = self.token_repo.count_tokens_ahead(token)
        token.cancelar(posicion_actual_cola)

        with self.uow:
            self.token_repo.save(token)
            self.uow.commit()

        snapshot = self.token_repo.get_queue_snapshot(
            service_id=token.service_id,
            target_date=token.target_date,
        )
        self.queue_notifier.notify_queue_updated(
            service_id=token.service_id,
            current_serving_number=snapshot.current_serving_number,
            total_tokens_issued=snapshot.total_tokens_issued,
        )

        if self.alerts_handler is not None:
            self.alerts_handler.handle_queue_updated(
                service_id=token.service_id,
                target_date=token.target_date,
            )

        return {
            "message": "Reserva cancelada exitosamente. El cupo ha sido liberado.",
            "token_id": token.id,
            "status": token.estado.value,
        }

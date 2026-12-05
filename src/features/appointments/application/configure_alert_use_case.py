"""Proximity Alert Configuration Use Case (CU-05 / B-004)."""

from __future__ import annotations

import uuid
from typing import Any, Dict

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.exceptions import (
    TokenModificationForbiddenError,
    TokenNoEncontradoError,
)
from src.features.appointments.domain.ports import (
    IDeviceLookupPort,
    IPushNotificationService,
    ITokenRepository,
)


class ConfigureAlertUseCase:
    """Configure proximity alert threshold and dispatch immediately if already reached."""

    def __init__(
        self,
        uow: IAppointmentUnitOfWork,
        token_repo: ITokenRepository,
        push_service: IPushNotificationService,
        device_lookup: IDeviceLookupPort,
    ) -> None:
        self.uow = uow
        self.token_repo = token_repo
        self.push_service = push_service
        self.device_lookup = device_lookup

    async def execute(
        self,
        token_id: uuid.UUID,
        paciente_id: uuid.UUID,
        threshold_tokens: int,
    ) -> Dict[str, Any]:
        """Set alert threshold (2, 3, or 5) on an active EN_ESPERA token."""
        token = self.token_repo.find_by_id(token_id)
        if token is None:
            raise TokenNoEncontradoError()

        if token.paciente_id != paciente_id:
            raise TokenModificationForbiddenError()

        current_position = self.token_repo.count_tokens_ahead(token)
        dispatched_now = token.configurar_alerta(
            threshold_tokens=threshold_tokens,
            current_position=current_position,
        )

        if dispatched_now:
            device_token = (
                self.device_lookup.get_device_token(paciente_id)
                or str(paciente_id)
            )
            await self.push_service.send_proximity_alert(
                device_token=device_token,
                token_number=token.token_number,
                tokens_remaining=current_position,
            )

        with self.uow:
            self.token_repo.save(token)
            self.uow.commit()

        return {
            "message": "Proximity alert configured successfully.",
            "token_id": token.id,
            "threshold_tokens": threshold_tokens,
            "alert_status": (
                "DISPATCHED_IMMEDIATELY" if dispatched_now else "CONFIGURED"
            ),
            "current_position": current_position,
        }

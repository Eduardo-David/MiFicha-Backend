"""Event handler evaluating proximity alerts upon queue updates (CU-05 / B-004)."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.ports import (
    IDeviceLookupPort,
    IPushNotificationService,
    ITokenRepository,
)


class CheckProximityAlertsHandler:
    """Evaluates EN_ESPERA tokens with pending alerts whenever queue positions shift."""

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

    async def handle_queue_updated_async(
        self,
        service_id: str,
        target_date: date,
    ) -> int:
        """Check all pending alert tokens and dispatch push notifications at most once."""
        pending_tokens = self.token_repo.find_pending_alert_tokens(
            service_id=service_id,
            target_date=target_date,
        )
        dispatched_count = 0

        for token in pending_tokens:
            current_position = self.token_repo.count_tokens_ahead(token)
            if token.evaluar_disparo_alerta(current_position):
                device_token = (
                    self.device_lookup.get_device_token(token.paciente_id)
                    or str(token.paciente_id)
                )
                await self.push_service.send_proximity_alert(
                    device_token=device_token,
                    token_number=token.token_number,
                    tokens_remaining=current_position,
                )
                with self.uow:
                    self.token_repo.save(token)
                    self.uow.commit()
                dispatched_count += 1

        return dispatched_count

    def handle_queue_updated(self, service_id: str, target_date: date) -> int:
        """Synchronous bridge usable from FastAPI worker threads or domain callbacks."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(
                self.handle_queue_updated_async(
                    service_id=service_id,
                    target_date=target_date,
                )
            )

        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(
                asyncio.run,
                self.handle_queue_updated_async(
                    service_id=service_id,
                    target_date=target_date,
                ),
            ).result(timeout=5.0)

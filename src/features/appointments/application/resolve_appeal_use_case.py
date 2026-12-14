"""Admin Sanction Appeal Review & Resolution Use Cases (CU-10 / B-009)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.exceptions import AppealNotFoundError
from src.features.appointments.domain.models import EstadoImpugnacion
from src.features.appointments.domain.ports import (
    IAppealRepository,
    IDeviceLookupPort,
    IPushNotificationService,
    ISanctionRepository,
)


class ListAppealHistoryUseCase:
    def __init__(self, appeal_repo: IAppealRepository) -> None:
        self.appeal_repo = appeal_repo

    def execute(self, estado: Optional[EstadoImpugnacion]) -> List[Dict[str, Any]]:
        appeals = self.appeal_repo.list_history(estado)
        names = self.appeal_repo.list_patient_names({appeal.paciente_id for appeal in appeals})
        return [
            {
                "appeal_id": appeal.id,
                "sancion_id": appeal.sancion_id,
                "paciente_id": appeal.paciente_id,
                "paciente_nombre": names.get(appeal.paciente_id),
                "motivo": appeal.motivo,
                "evidencia_url": appeal.evidencia_url,
                "estado": appeal.estado.value,
                "created_at": appeal.created_at,
                "resolved_at": appeal.resolved_at,
                "motivo_rechazo": appeal.motivo_rechazo,
            }
            for appeal in appeals
        ]


class ListPendingAppealsUseCase:
    """List appeals in PENDIENTE_DE_REVISION state for admin triage."""

    def __init__(self, appeal_repo: IAppealRepository) -> None:
        self.appeal_repo = appeal_repo

    def execute(self) -> List[Dict[str, Any]]:
        appeals = self.appeal_repo.list_pending()
        names = self.appeal_repo.list_patient_names({appeal.paciente_id for appeal in appeals})
        return [
            {
                "appeal_id": appeal.id,
                "sancion_id": appeal.sancion_id,
                "paciente_id": appeal.paciente_id,
                "paciente_nombre": names.get(appeal.paciente_id),
                "motivo": appeal.motivo,
                "evidencia_url": appeal.evidencia_url,
                "estado": appeal.estado.value,
                "created_at": appeal.created_at,
            }
            for appeal in appeals
        ]


class ResolveAppealUseCase:
    """Approve (revoke sanction) or reject an appeal atomically with push feedback."""

    def __init__(
        self,
        uow: IAppointmentUnitOfWork,
        appeal_repo: IAppealRepository,
        sanction_repo: ISanctionRepository,
        push_service: IPushNotificationService,
        device_lookup: IDeviceLookupPort,
    ) -> None:
        self.uow = uow
        self.appeal_repo = appeal_repo
        self.sanction_repo = sanction_repo
        self.push_service = push_service
        self.device_lookup = device_lookup

    async def execute(
        self,
        appeal_id: uuid.UUID,
        decision: str,
        rejection_reason: Optional[str] = None,
        current_time: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Resolve pending appeal and atomically revoke sanction when APPROVED."""
        appeal = self.appeal_repo.find_by_id(appeal_id)
        if appeal is None:
            raise AppealNotFoundError()

        appeal.resolver(
            decision=decision,
            rejection_reason=rejection_reason,
            current_time=current_time,
        )

        sanction_cleared = False
        with self.uow:
            if appeal.estado == EstadoImpugnacion.APROBADA:
                sanction = self.sanction_repo.find_by_id(appeal.sancion_id)
                if sanction is not None:
                    sanction.revocar(current_time=current_time)
                    self.sanction_repo.save(sanction)
                    sanction_cleared = True
            self.appeal_repo.save(appeal)
            self.uow.commit()

        device_token = (
            self.device_lookup.get_device_token(appeal.paciente_id)
            or str(appeal.paciente_id)
        )
        if appeal.estado == EstadoImpugnacion.APROBADA:
            await self.push_service.send_push_notification(
                device_token=device_token,
                title="Impugnación Aprobada",
                body=(
                    "Su impugnación ha sido aprobada. "
                    "Su cuenta ha sido reactivada exitosamente"
                ),
                sound="alert_sound.mp3",
            )
        else:
            await self.push_service.send_push_notification(
                device_token=device_token,
                title="Impugnación Rechazada",
                body=f"Su impugnación fue rechazada. Motivo: {appeal.motivo_rechazo}",
                sound="alert_sound.mp3",
            )

        return {
            "message": "La impugnación ha sido resuelta exitosamente.",
            "appeal_id": appeal.id,
            "status": decision,
            "sanction_cleared": sanction_cleared,
        }

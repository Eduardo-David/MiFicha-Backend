"""Event consumer handler applying automatic 48h sanctions on unexcused absences (CU-08 / B-007)."""

from __future__ import annotations

from typing import Optional

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.events import InasistenciaRegistradaEvent
from src.features.appointments.domain.exceptions import DuplicateSanctionEventError
from src.features.appointments.domain.models import SancionPaciente
from src.features.appointments.domain.ports import (
    IAbsenceEventPublisher,
    IDeviceLookupPort,
    IPushNotificationService,
    ISanctionRepository,
)


class ApplySanctionHandler:
    """Consume InasistenciaRegistradaEvent idempotently and dispatch push notice."""

    def __init__(
        self,
        uow: IAppointmentUnitOfWork,
        sanction_repo: ISanctionRepository,
        push_service: IPushNotificationService,
        device_lookup: IDeviceLookupPort,
    ) -> None:
        self.uow = uow
        self.sanction_repo = sanction_repo
        self.push_service = push_service
        self.device_lookup = device_lookup

    async def handle(
        self,
        event: InasistenciaRegistradaEvent,
    ) -> Optional[SancionPaciente]:
        """Record or additively extend a 48-hour sanction and notify the patient."""
        if self.sanction_repo.find_by_appointment_id(event.appointment_id) is not None:
            return None

        active = self.sanction_repo.find_active_for_patient(
            event.paciente_id,
            current_time=event.timestamp,
        )
        new_sanction, _is_extension = SancionPaciente.registrar_inasistencia(
            paciente_id=event.paciente_id,
            appointment_id=event.appointment_id,
            timestamp=event.timestamp,
            active_sanction=active,
        )

        try:
            with self.uow:
                if active is not None:
                    active.is_active = False
                    self.sanction_repo.save(active)
                self.sanction_repo.save(new_sanction)
                self.uow.commit()
        except DuplicateSanctionEventError:
            return None

        device_token = (
            self.device_lookup.get_device_token(event.paciente_id)
            or str(event.paciente_id)
        )
        expires_iso = new_sanction.expires_at.isoformat().replace("+00:00", "Z")
        await self.push_service.send_push_notification(
            device_token=device_token,
            title="Cuenta Suspendida por Inasistencia",
            body=(
                "Se ha registrado inasistencia a su cita. Su cuenta ha sido suspendida "
                f"por 48 horas (hasta {expires_iso}). Podrá enviar una impugnación desde la app."
            ),
            sound="alert_sound.mp3",
        )
        return new_sanction


class InProcessAbsenceEventPublisher(IAbsenceEventPublisher):
    """Event publisher adapter forwarding absence events to ApplySanctionHandler."""

    def __init__(self, handler: ApplySanctionHandler) -> None:
        self.handler = handler

    async def publish_absence(self, event: InasistenciaRegistradaEvent) -> None:
        await self.handler.handle(event)

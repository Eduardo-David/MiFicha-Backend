"""Application use cases for Medical Token Reservation & Queue Status (CU-03 / B-002)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timezone
from typing import Any, Dict, Optional

from src.features.appointments.application.ports import (
    DailyScheduleConfig,
    IAppointmentUnitOfWork,
    IScheduleQuotaProvider,
)
from src.features.appointments.domain.exceptions import (
    DoctorNoDisponibleError,
    HorarioFechaNoDisponibleError,
    FichaActivaDuplicadaError,
    PacienteSancionadoError,
    ServicioNoDisponibleError,
)
from src.features.appointments.domain.models import (
    DEFAULT_CONSULTATION_MINUTES,
    DEFAULT_DAILY_QUOTA,
    FichaMedica,
)
from src.features.appointments.domain.ports import (
    IQueueNotifier,
    ISanctionRepository,
    ITokenRepository,
)
from src.features.services.domain.models import Shift
from src.features.services.domain.ports import IServiceRepository
from src.features.users.domain.ports import IUserRepository


class DefaultScheduleQuotaProvider(IScheduleQuotaProvider):
    """Default daily schedule provider until B-005 doctor schedules are integrated."""

    def __init__(
        self,
        default_start_time: time = time(8, 0),
        default_max_tokens: int = DEFAULT_DAILY_QUOTA,
    ) -> None:
        self.default_start_time = default_start_time
        self.default_max_tokens = default_max_tokens

    def get_daily_config(
        self,
        service_id: str,
        doctor_id: uuid.UUID,
        target_date: date,
    ) -> DailyScheduleConfig:
        return DailyScheduleConfig(
            start_time=self.default_start_time,
            max_tokens=self.default_max_tokens,
        )


class ReserveTokenUseCase:
    """Coordinate token reservation with sanctions, RN-03, and pessimistic locking."""

    def __init__(
        self,
        uow: IAppointmentUnitOfWork,
        token_repo: ITokenRepository,
        sanction_repo: ISanctionRepository,
        service_repo: IServiceRepository,
        user_repo: IUserRepository,
        queue_notifier: IQueueNotifier,
        schedule_provider: Optional[IScheduleQuotaProvider] = None,
    ) -> None:
        self.uow = uow
        self.token_repo = token_repo
        self.sanction_repo = sanction_repo
        self.service_repo = service_repo
        self.user_repo = user_repo
        self.queue_notifier = queue_notifier
        self.schedule_provider = schedule_provider or DefaultScheduleQuotaProvider()

    def execute(
        self,
        paciente_id: uuid.UUID,
        service_id: uuid.UUID,
        doctor_id: uuid.UUID,
        target_date: date,
        current_time: Optional[datetime] = None,
        turno: Shift | None = None,
        schedule_id: str | None = None,
    ) -> Dict[str, Any]:
        """Reserve the next sequential medical token for an authenticated patient."""
        now = current_time or datetime.now(timezone.utc)
        service_id_str = str(service_id)

        service = self.service_repo.find_by_id(service_id_str)
        if service is None or not service.is_active:
            raise ServicioNoDisponibleError()

        doctor = self.user_repo.find_by_id(doctor_id)
        if doctor is None or doctor.role != "doctor" or not doctor.is_active:
            raise DoctorNoDisponibleError()

        active_sanction = self.sanction_repo.find_active_for_patient(
            paciente_id=paciente_id,
            current_time=now,
        )
        if active_sanction is not None and active_sanction.esta_activa(now):
            exp = active_sanction.expires_at
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            raise PacienteSancionadoError(
                exp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            )

        with self.uow:
            self.token_repo.lock_service(service_id_str)
            existing_token = self.token_repo.find_active_by_patient_and_service(paciente_id, service_id_str)
            if existing_token is not None:
                raise FichaActivaDuplicadaError(token_number=existing_token.token_number)

            slot = self.schedule_provider.reserve_slot(service_id_str, doctor_id, target_date, turno, schedule_id)
            if slot is not None:
                correlative_number = slot.token_number
                estimated_time = slot.estimated_time
            else:
                if turno is not None or schedule_id is not None:
                    raise HorarioFechaNoDisponibleError("No hay un bloque habilitado para ese turno y fecha")
                schedule_cfg = self.schedule_provider.get_daily_config(service_id_str, doctor_id, target_date)
                correlative_number = self.token_repo.acquire_next_token_number(
                    service_id=service_id_str,
                    doctor_id=doctor_id,
                    target_date=target_date,
                    max_quota=schedule_cfg.max_tokens,
                )
                estimated_time = FichaMedica.calculate_estimated_time(
                    target_date, schedule_cfg.start_time, correlative_number,
                )
            token = FichaMedica(
                paciente_id=paciente_id,
                service_id=service_id_str,
                doctor_id=doctor_id,
                target_date=target_date,
                token_number=correlative_number,
                estimated_time=estimated_time,
                schedule_id=slot.schedule_id if slot else None,
                turno=slot.turno.value if slot else None,
            )
            self.token_repo.save(token)
            self.uow.commit()

        snapshot = self.token_repo.get_queue_snapshot(
            service_id=service_id_str,
            target_date=target_date,
        )
        tokens_ahead = self.token_repo.count_tokens_ahead(token)

        self.queue_notifier.notify_queue_updated(
            service_id=service_id_str,
            current_serving_number=snapshot.current_serving_number,
            total_tokens_issued=snapshot.total_tokens_issued,
        )

        return {
            "id": token.id,
            "token_number": token.token_number,
            "estimated_time": token.estimated_time,
            "tokens_ahead": tokens_ahead,
            "service_name": service.nombre,
            "status": token.estado.value,
            "schedule_id": token.schedule_id,
            "turno": token.turno,
            "target_date": token.target_date,
            "reagendado": token.reagendado,
        }


class GetQueueStatusUseCase:
    """Retrieve live queue metrics for a medical service and target date."""

    def __init__(self, token_repo: ITokenRepository) -> None:
        self.token_repo = token_repo

    def execute(self, service_id: uuid.UUID, target_date: date) -> Dict[str, Any]:
        snapshot = self.token_repo.get_queue_snapshot(
            service_id=str(service_id),
            target_date=target_date,
        )
        return {
            "service_id": snapshot.service_id,
            "current_serving_number": snapshot.current_serving_number,
            "total_tokens_issued": snapshot.total_tokens_issued,
            "tokens_in_line": snapshot.tokens_in_line,
            "estimated_wait_minutes": snapshot.tokens_in_line * DEFAULT_CONSULTATION_MINUTES,
        }

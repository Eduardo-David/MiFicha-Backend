"""Doctor Schedule Configuration & Retrieval Use Cases (CU-06 / B-005)."""

from __future__ import annotations

import uuid
from datetime import time
from typing import Any, Dict, List

from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.domain.exceptions import (
    AgendaConReservasError,
    ServiceNotFoundError,
    ServiceValidationError,
    UnauthorizedScheduleModificationError,
)
from src.features.services.domain.models import (
    AgendaDoctor,
    DayOfWeekEnum,
    HorarioAtencion,
)
from src.features.services.domain.ports import (
    IActiveReservationChecker,
    IScheduleRepository,
    IServiceRepository,
)
from src.features.users.domain.ports import IUserRepository


class ConfigureScheduleUseCase:
    """Configure weekly recurring attention ranges and quotas for a doctor."""

    def __init__(
        self,
        uow: IServiceUnitOfWork,
        schedule_repo: IScheduleRepository,
        service_repo: IServiceRepository,
        user_repo: IUserRepository,
        reservation_checker: IActiveReservationChecker,
    ) -> None:
        self.uow = uow
        self.schedule_repo = schedule_repo
        self.service_repo = service_repo
        self.user_repo = user_repo
        self.reservation_checker = reservation_checker

    def execute(
        self,
        caller_id: uuid.UUID,
        caller_role: str,
        service_id: uuid.UUID,
        doctor_id: uuid.UUID,
        schedule_blocks: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Validate RBAC, active bookings, slot capacities, and overlaps before saving."""
        if caller_role != "admin" and not (
            caller_role == "doctor" and caller_id == doctor_id
        ):
            raise UnauthorizedScheduleModificationError()

        service_id_str = str(service_id)
        service = self.service_repo.find_by_id(service_id_str)
        if service is None or not service.is_active:
            raise ServiceNotFoundError()

        doctor = self.user_repo.lock_by_id(doctor_id)
        if doctor is None or doctor.role != "doctor" or not doctor.is_active:
            raise ServiceValidationError(
                "Médico no encontrado o inactivo",
                field="doctor_id",
            )

        if doctor.especialidad_id and doctor.especialidad_id != service_id_str:
            raise ServiceValidationError(
                "El servicio debe coincidir con la especialidad asignada al médico",
                field="service_id",
            )

        new_schedules: List[HorarioAtencion] = []
        for item in schedule_blocks:
            block = HorarioAtencion(
                service_id=service_id_str,
                doctor_id=doctor_id,
                day_of_week=DayOfWeekEnum(item["day_of_week"]),
                start_time=item["start_time"],
                end_time=item["end_time"],
                max_tokens=item["max_tokens"],
            )
            new_schedules.append(block)

        # Intra-request overlap check via aggregate
        AgendaDoctor(
            doctor_id=doctor_id,
            service_id=service_id_str,
            schedules=new_schedules,
        )

        existing = self.schedule_repo.get_by_doctor(doctor_id)
        existing_days = {item.day_of_week for item in existing}

        for block in new_schedules:
            if (
                block.day_of_week in existing_days
                and self.reservation_checker.has_active_reservations(
                    doctor_id=doctor_id,
                    day_of_week=block.day_of_week,
                )
            ):
                raise AgendaConReservasError()

            HorarioAtencion.validar_sin_traslape(existing, block)

        with self.uow:
            self.schedule_repo.save_many(new_schedules)
            self.uow.commit()

        all_active = self.schedule_repo.get_by_doctor(doctor_id)
        return {
            "message": "Agenda y horarios de atención configurados exitosamente.",
            "doctor_id": doctor_id,
            "service_id": service_id,
            "active_schedules_count": len(all_active),
        }


class GetDoctorSchedulesUseCase:
    """Retrieve active recurring schedules for a given doctor."""

    def __init__(self, schedule_repo: IScheduleRepository, user_repo: IUserRepository) -> None:
        self.schedule_repo = schedule_repo
        self.user_repo = user_repo

    def execute(self, doctor_id: uuid.UUID) -> Dict[str, Any]:
        schedules = self.schedule_repo.get_by_doctor(doctor_id)
        if schedules:
            service_id = schedules[0].service_id
        else:
            doctor = self.user_repo.find_by_id(doctor_id)
            service_id = (
                doctor.especialidad_id
                if doctor and doctor.role == "doctor" and doctor.is_active
                else None
            )
        return {
            "doctor_id": doctor_id,
            "service_id": service_id,
            "schedules": schedules,
        }

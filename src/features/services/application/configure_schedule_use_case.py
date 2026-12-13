"""Doctor Schedule Configuration & Retrieval Use Cases (CU-06 / B-005)."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import date, datetime, time
from typing import Any, Dict, List

from src.features.services.domain.calendar import HOSPITAL_TZ
from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.domain.exceptions import (
    AgendaConReservasError,
    ServiceNotFoundError,
    ScheduleBlockNotFoundError,
    ServiceValidationError,
    UnauthorizedScheduleModificationError,
)
from src.features.services.domain.models import (
    AgendaDoctor,
    DayOfWeekEnum,
    HorarioAtencion,
    Shift,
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

        self.reservation_checker.lock_service(service_id_str)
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

        existing = {block.id: block for block in self.schedule_repo.get_by_doctor(doctor_id)}
        proposed = existing.copy()
        writes: list[HorarioAtencion] = []
        edited: set[str] = set()
        today = datetime.now(HOSPITAL_TZ).date()
        for item in schedule_blocks:
            block_id = item.get("id")
            previous = existing.get(str(block_id)) if block_id else None
            if block_id and (previous is None or previous.service_id != service_id_str):
                raise ScheduleBlockNotFoundError()
            if previous and previous.id in edited:
                raise ServiceValidationError("El bloque aparece mas de una vez", field="id")

            start, end = item["start_time"], item["end_time"]
            if start.tzinfo is not None or end.tzinfo is not None:
                raise ServiceValidationError("Envie horas locales sin zona horaria", field="start_time")
            shift = Shift.from_start_time(start)
            explicit_shift = item.get("turno")
            if explicit_shift is not None and explicit_shift != shift:
                raise ServiceValidationError("El turno no coincide con la hora de inicio", field="turno")
            if shift == Shift.MORNING and end > time(12):
                raise ServiceValidationError("Separe el horario que cruza las 12:00 en dos bloques", field="end_time")

            effective_from = item.get("effective_from")
            if effective_from is not None and effective_from < today:
                raise ServiceValidationError("effective_from debe ser hoy o una fecha posterior", field="effective_from")
            values = dict(
                service_id=service_id_str, doctor_id=doctor_id,
                day_of_week=DayOfWeekEnum(item["day_of_week"]), start_time=start,
                end_time=end, max_tokens=item["max_tokens"],
            )
            if previous is None:
                block = HorarioAtencion(**values, effective_from=effective_from or today)
            else:
                edited.add(previous.id)
                if previous.effective_until and (effective_from or today) >= previous.effective_until:
                    raise ServiceValidationError("El bloque ya tiene una version posterior", field="id")
                if effective_from is None and replace(previous, **values) == previous:
                    continue
                cutoff = effective_from or today
                conflict = self.reservation_checker.find_schedule_change_conflict(previous, cutoff)
                if conflict is not None:
                    raise AgendaConReservasError(
                        str(previous.doctor_id), previous.id, conflict.target_date.isoformat(), conflict.reason,
                    )
                if effective_from and (previous.effective_from is None or effective_from > previous.effective_from):
                    ending = replace(previous, effective_until=effective_from)
                    proposed[ending.id] = ending
                    writes.append(ending)
                    block = HorarioAtencion(**values, effective_from=effective_from, effective_until=previous.effective_until)
                else:
                    block = replace(previous, **values, effective_from=effective_from or previous.effective_from)
            proposed[block.id] = block
            writes.append(block)

        AgendaDoctor(doctor_id=doctor_id, service_id=service_id_str, schedules=list(proposed.values()))

        with self.uow:
            self.schedule_repo.save_many(writes)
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

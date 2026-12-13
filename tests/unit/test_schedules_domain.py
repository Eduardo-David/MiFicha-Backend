"""Unit tests for Doctor Schedule Configuration domain & use case (CU-06 / B-005)."""

from __future__ import annotations

import uuid
from datetime import date, time
from typing import Dict, List, Optional

import pytest

from src.features.appointments.data.schedule_provider import ScheduleRepositoryQuotaProvider
from src.features.services.application.configure_schedule_use_case import (
    ConfigureScheduleUseCase,
)
from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.domain.exceptions import (
    AgendaConReservasError,
    CapacidadExcedidaError,
    HorarioTraslapadoError,
    UnauthorizedScheduleModificationError,
)
from src.features.services.domain.models import (
    AgendaDoctor,
    DayOfWeekEnum,
    HorarioAtencion,
    ServicioMedico,
)
from src.features.services.domain.ports import (
    IActiveReservationChecker,
    IScheduleRepository,
    IServiceRepository,
)
from src.features.users.domain.models import User
from src.features.users.domain.ports import IUserRepository


class _DummyServiceUoW(IServiceUnitOfWork):
    def __init__(self) -> None:
        self.committed = False

    def __enter__(self) -> _DummyServiceUoW:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        pass


class _MemScheduleRepo(IScheduleRepository):
    def __init__(self) -> None:
        self.blocks: List[HorarioAtencion] = []

    def get_by_doctor(self, doctor_id: uuid.UUID) -> List[HorarioAtencion]:
        return [b for b in self.blocks if b.doctor_id == doctor_id and b.is_active]

    def get_for_doctor_and_day(self, doctor_id: uuid.UUID, day_of_week: DayOfWeekEnum) -> List[HorarioAtencion]:
        return [b for b in self.blocks if b.doctor_id == doctor_id and b.day_of_week == day_of_week and b.is_active]

    def save_many(self, schedules: List[HorarioAtencion]) -> None:
        self.blocks.extend(schedules)


class _MemServiceRepo(IServiceRepository):
    def __init__(self) -> None:
        self.services: Dict[str, ServicioMedico] = {}

    def save(self, service: ServicioMedico) -> None:
        self.services[service.id] = service

    def find_by_id(self, service_id: str) -> Optional[ServicioMedico]:
        return self.services.get(service_id)

    def find_by_name_insensitive(self, nombre: str) -> Optional[ServicioMedico]:
        return None

    def list_all(self, active_only: bool = False) -> List[ServicioMedico]:
        return list(self.services.values())


class _MemUserRepo(IUserRepository):
    def __init__(self) -> None:
        self.users: Dict[uuid.UUID, User] = {}

    def save(self, user: User) -> None:
        self.users[user.id] = user

    def find_by_id(self, user_id: uuid.UUID) -> Optional[User]:
        return self.users.get(user_id)

    def find_by_email(self, email: str) -> Optional[User]:
        return None

    def delete(self, user_id: uuid.UUID) -> None:
        self.users.pop(user_id, None)


class _StubReservationChecker(IActiveReservationChecker):
    def __init__(self, has_bookings: bool = False) -> None:
        self.has_bookings = has_bookings

    def find_schedule_change_conflict(self, block, from_date):
        from src.features.services.domain.ports import ScheduleChangeConflict

        return ScheduleChangeConflict(from_date, "active_reservations") if self.has_bookings else None


def test_horario_capacity_and_overlap_invariants():
    service_id = str(uuid.uuid4())
    doctor_id = uuid.uuid4()

    # 1 hour window = max 4 slots of 15 min
    valid = HorarioAtencion(
        service_id=service_id,
        doctor_id=doctor_id,
        day_of_week=DayOfWeekEnum.MONDAY,
        start_time=time(8, 0),
        end_time=time(9, 0),
        max_tokens=4,
    )
    assert valid.max_tokens == 4

    with pytest.raises(CapacidadExcedidaError):
        HorarioAtencion(
            service_id=service_id,
            doctor_id=doctor_id,
            day_of_week=DayOfWeekEnum.MONDAY,
            start_time=time(8, 0),
            end_time=time(9, 0),
            max_tokens=10,
        )

    overlapping = HorarioAtencion(
        service_id=service_id,
        doctor_id=doctor_id,
        day_of_week=DayOfWeekEnum.MONDAY,
        start_time=time(8, 30),
        end_time=time(10, 0),
        max_tokens=4,
    )
    assert valid.se_traslapa_con(overlapping) is True
    with pytest.raises(HorarioTraslapadoError):
        AgendaDoctor(doctor_id=doctor_id, service_id=service_id, schedules=[valid, overlapping])


def test_configure_schedule_use_case_rbac_active_reservations_and_quota_provider():
    schedule_repo = _MemScheduleRepo()
    service_repo = _MemServiceRepo()
    user_repo = _MemUserRepo()
    uow = _DummyServiceUoW()

    service = ServicioMedico(nombre="Cardiología", descripcion="Desc", requisitos="Req")
    service_repo.save(service)
    doctor_id = uuid.uuid4()
    other_doctor_id = uuid.uuid4()
    user_repo.save(User(id=doctor_id, email="doc@hospital.com", password_hash="x", role="doctor", is_active=True))

    uc = ConfigureScheduleUseCase(
        uow=uow,
        schedule_repo=schedule_repo,
        service_repo=service_repo,
        user_repo=user_repo,
        reservation_checker=_StubReservationChecker(has_bookings=False),
    )

    with pytest.raises(UnauthorizedScheduleModificationError):
        uc.execute(
            caller_id=other_doctor_id,
            caller_role="doctor",
            service_id=uuid.UUID(service.id),
            doctor_id=doctor_id,
            schedule_blocks=[],
        )

    res = uc.execute(
        caller_id=doctor_id,
        caller_role="doctor",
        service_id=uuid.UUID(service.id),
        doctor_id=doctor_id,
        schedule_blocks=[
            {
                "day_of_week": "MONDAY",
                "start_time": time(8, 0),
                "end_time": time(10, 0),
                "max_tokens": 8,
            }
        ],
    )
    assert res["active_schedules_count"] == 1
    assert uow.committed is True

    provider = ScheduleRepositoryQuotaProvider(schedule_repo)
    monday_cfg = provider.get_daily_config(service.id, doctor_id, date(2026, 6, 15))  # Monday
    assert monday_cfg.start_time == time(8, 0)
    assert monday_cfg.max_tokens == 8

    # Editing an existing block while active reservations exist -> AgendaConReservasError
    uc_with_bookings = ConfigureScheduleUseCase(
        uow=uow,
        schedule_repo=schedule_repo,
        service_repo=service_repo,
        user_repo=user_repo,
        reservation_checker=_StubReservationChecker(has_bookings=True),
    )
    with pytest.raises(AgendaConReservasError):
        uc_with_bookings.execute(
            caller_id=doctor_id,
            caller_role="doctor",
            service_id=uuid.UUID(service.id),
            doctor_id=doctor_id,
            schedule_blocks=[
                {
                    "day_of_week": "MONDAY",
                    "id": schedule_repo.blocks[0].id,
                    "start_time": time(14, 0),
                    "end_time": time(16, 0),
                    "max_tokens": 4,
                }
            ],
        )

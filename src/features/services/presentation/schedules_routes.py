"""FastAPI router for Doctor Schedules (/api/v1/doctors/schedules)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from src.core.database import get_session
from src.core.security import get_current_user, require_doctor, require_roles
from src.features.appointments.data.models import FichaMedicaDB
from src.features.appointments.data.repositories import SqlAlchemyTokenRepository
from src.features.services.domain.calendar import HOSPITAL_TZ
from src.features.appointments.domain.models import EstadoFicha
from src.features.services.application.configure_schedule_use_case import (
    ConfigureScheduleUseCase,
    GetDoctorSchedulesUseCase,
)
from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.data.dated_schedules import DatedSchedules, RescheduleConflict, ScheduleBlockNotFound
from src.features.services.data.models import ScheduleDateOverrideDB
from src.features.services.data.repositories import SqlAlchemyScheduleRepository
from src.features.services.domain.exceptions import (
    AgendaConReservasError,
    CapacidadExcedidaError,
    HorarioTraslapadoError,
    ServiceNotFoundError,
    ScheduleBlockNotFoundError,
    ServiceValidationError,
    UnauthorizedScheduleModificationError,
)
from src.features.services.domain.models import DayOfWeekEnum, HorarioAtencion, Shift
from src.features.services.domain.ports import (
    IActiveReservationChecker,
    IScheduleRepository,
    IServiceRepository,
)
from src.features.services.presentation.routes import (
    get_service_repository,
    get_service_unit_of_work,
)
from src.features.users.domain.models import User
from src.features.users.domain.ports import IUserRepository
from src.features.users.presentation.routes import get_user_repository

schedules_router = APIRouter()
doctors_router = APIRouter()
require_schedule_editor = require_roles(
    "doctor",
    "admin",
    detail="No tiene autorización para modificar la agenda de este médico",
)


class CurrentDoctorResponse(BaseModel):
    doctor_id: uuid.UUID
    service_id: Optional[str] = None


@doctors_router.get("/me", response_model=CurrentDoctorResponse)
def get_current_doctor(doctor: User = Depends(require_doctor)) -> CurrentDoctorResponse:
    """Return the authenticated doctor's identity and assigned specialty."""
    return CurrentDoctorResponse(doctor_id=doctor.id, service_id=doctor.especialidad_id)


class ScheduleBlockSchema(BaseModel):
    """Single recurring weekday schedule block."""

    id: Optional[uuid.UUID] = None
    turno: Optional[Shift] = None
    effective_from: Optional[date] = None
    day_of_week: DayOfWeekEnum
    start_time: time
    end_time: time
    max_tokens: int = Field(..., gt=0, le=100)


class DoctorScheduleCreateRequest(BaseModel):
    """Request payload for configuring doctor schedules."""

    service_id: uuid.UUID
    doctor_id: uuid.UUID
    schedules: List[ScheduleBlockSchema] = Field(..., min_length=1)


class DoctorScheduleCreateResponse(BaseModel):
    """Response payload after configuring doctor schedules."""

    message: str
    doctor_id: uuid.UUID
    service_id: uuid.UUID
    active_schedules_count: int


class ScheduleBlockResponse(BaseModel):
    """Schedule block item returned in GET doctor schedules."""

    id: str
    day_of_week: DayOfWeekEnum
    start_time: time
    end_time: time
    max_tokens: int
    effective_from: Optional[date]
    effective_until: Optional[date]
    turno: Shift


class DoctorSchedulesResponse(BaseModel):
    """Response payload listing a doctor's active schedules."""

    doctor_id: uuid.UUID
    service_id: Optional[str] = None
    schedules: List[ScheduleBlockResponse]


class AppointmentActiveReservationChecker(IActiveReservationChecker):
    """Checks EN_ESPERA patient tokens in PostgreSQL without altering appointments."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def lock_service(self, service_id: str) -> None:
        SqlAlchemyTokenRepository(self.session).lock_service(service_id)

    def blocks_schedule_change(self, block: HorarioAtencion, from_date: date) -> bool:
        overrides = self.session.exec(select(ScheduleDateOverrideDB.schedule_id).where(
            ScheduleDateOverrideDB.schedule_id == block.id,
            ScheduleDateOverrideDB.target_date >= from_date,
        )).first()
        if overrides is not None:
            return True
        token = FichaMedicaDB
        rows = self.session.exec(select(token.schedule_id, token.target_date).where(
            token.doctor_id == block.doctor_id,
            token.service_id == block.service_id,
            token.target_date >= from_date,
            token.estado.in_([EstadoFicha.EN_ESPERA.value, EstadoFicha.ATENDIENDO.value]),
        ))
        weekday = list(DayOfWeekEnum).index(block.day_of_week)
        return any(key == block.id or (key is None and day.weekday() == weekday) for key, day in rows)

    def has_active_reservations(
        self,
        doctor_id: uuid.UUID,
        day_of_week: Optional[DayOfWeekEnum] = None,
    ) -> bool:
        rows = self.session.exec(
            select(FichaMedicaDB).where(
                FichaMedicaDB.doctor_id == doctor_id,
                FichaMedicaDB.estado == EstadoFicha.EN_ESPERA.value,
            )
        ).all()
        if day_of_week is None:
            return len(rows) > 0
        weekdays = list(DayOfWeekEnum)
        return any(weekdays[row.target_date.weekday()] == day_of_week for row in rows)


# Dependency Providers
def get_schedule_repository(
    session: Session = Depends(get_session),
) -> IScheduleRepository:
    return SqlAlchemyScheduleRepository(session)


def get_active_reservation_checker(
    session: Session = Depends(get_session),
) -> IActiveReservationChecker:
    return AppointmentActiveReservationChecker(session)


def get_configure_schedule_use_case(
    uow: IServiceUnitOfWork = Depends(get_service_unit_of_work),
    schedule_repo: IScheduleRepository = Depends(get_schedule_repository),
    service_repo: IServiceRepository = Depends(get_service_repository),
    user_repo: IUserRepository = Depends(get_user_repository),
    reservation_checker: IActiveReservationChecker = Depends(
        get_active_reservation_checker
    ),
) -> ConfigureScheduleUseCase:
    return ConfigureScheduleUseCase(
        uow=uow,
        schedule_repo=schedule_repo,
        service_repo=service_repo,
        user_repo=user_repo,
        reservation_checker=reservation_checker,
    )


def get_doctor_schedules_use_case(
    schedule_repo: IScheduleRepository = Depends(get_schedule_repository),
    user_repo: IUserRepository = Depends(get_user_repository),
) -> GetDoctorSchedulesUseCase:
    return GetDoctorSchedulesUseCase(schedule_repo=schedule_repo, user_repo=user_repo)


@schedules_router.post(
    "",
    response_model=DoctorScheduleCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
def configure_doctor_schedule(
    request: DoctorScheduleCreateRequest,
    caller: User = Depends(require_schedule_editor),
    use_case: ConfigureScheduleUseCase = Depends(get_configure_schedule_use_case),
) -> DoctorScheduleCreateResponse:
    """Configure recurring weekly schedules and daily quotas for a doctor."""
    try:
        result = use_case.execute(
            caller_id=caller.id,
            caller_role=caller.role,
            service_id=request.service_id,
            doctor_id=request.doctor_id,
            schedule_blocks=[block.model_dump() for block in request.schedules],
        )
        return DoctorScheduleCreateResponse(**result)
    except UnauthorizedScheduleModificationError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        )
    except AgendaConReservasError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )
    except HorarioTraslapadoError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )
    except (CapacidadExcedidaError, ServiceValidationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        )
    except ScheduleBlockNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Bloque de horario inexistente") from exc
    except ServiceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        )


@schedules_router.get(
    "/{doctor_id}",
    response_model=DoctorSchedulesResponse,
    status_code=status.HTTP_200_OK,
)
def get_doctor_schedules(
    doctor_id: uuid.UUID,
    _current_user: User = Depends(get_current_user),
    use_case: GetDoctorSchedulesUseCase = Depends(get_doctor_schedules_use_case),
) -> DoctorSchedulesResponse:
    """Retrieve active schedule blocks for a given doctor."""
    result = use_case.execute(doctor_id=doctor_id)
    return DoctorSchedulesResponse(
        doctor_id=result["doctor_id"],
        service_id=result["service_id"],
        schedules=[
            ScheduleBlockResponse(
                id=item.id,
                day_of_week=item.day_of_week,
                start_time=item.start_time,
                end_time=item.end_time,
                max_tokens=item.max_tokens,
                turno=Shift.from_start_time(item.start_time),
                effective_from=item.effective_from,
                effective_until=item.effective_until,
            )
            for item in result["schedules"]
        ],
    )


class AvailabilityBlockResponse(BaseModel):
    schedule_id: str
    turno: Shift
    start_time: time
    end_time: time
    is_blocked: bool
    max_tokens: int
    base_max_tokens: int
    extra_capacity: int
    active_tokens: int
    free_tokens: int


class ScheduleAvailabilityResponse(BaseModel):
    doctor_id: uuid.UUID
    service_id: str
    target_date: date
    turno: Optional[Shift]
    available: bool
    free_tokens: int
    blocks: List[AvailabilityBlockResponse]


class RescheduleBlockRequest(BaseModel):
    target_date: date


class RescheduledTokenResponse(BaseModel):
    token_id: uuid.UUID
    doctor_id: uuid.UUID
    schedule_id: str
    target_date: date
    turno: Shift
    token_number: int
    estimated_time: datetime
    status: str
    reagendado: bool
    rescheduled_at: datetime


class RescheduleBlockResponse(BaseModel):
    schedule_id: str
    service_id: str
    doctor_id: uuid.UUID
    target_date: date
    turno: Shift
    is_blocked: bool
    rescheduled_count: int
    tokens: List[RescheduledTokenResponse]


@schedules_router.get("/{doctor_id}/availability", response_model=ScheduleAvailabilityResponse)
def get_schedule_availability(
    doctor_id: uuid.UUID,
    service_id: uuid.UUID,
    target_date: date,
    turno: Optional[Shift] = None,
    caller: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> dict:
    return DatedSchedules(session).availability(
        str(service_id), doctor_id, target_date, turno, include_blocked=caller.role != "patient",
    )


@schedules_router.post("/{schedule_id}/reschedule", response_model=RescheduleBlockResponse)
def reschedule_block(
    schedule_id: uuid.UUID,
    request: RescheduleBlockRequest,
    caller: User = Depends(require_schedule_editor),
    session: Session = Depends(get_session),
) -> dict:
    try:
        return DatedSchedules(session).reschedule(caller, str(schedule_id), request.target_date)
    except ScheduleBlockNotFound as exc:
        raise HTTPException(status_code=404, detail="Horario inexistente o no habilitado para esa fecha") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Solo puede reagendar su propio horario") from exc
    except RescheduleConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class AvailableDoctorResponse(ScheduleAvailabilityResponse):
    doctor_name: Optional[str]


@schedules_router.get("/availability/by-service", response_model=List[AvailableDoctorResponse])
def get_available_doctors(
    service_id: uuid.UUID,
    target_date: date,
    turno: Shift,
    _caller: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> list[dict]:
    return DatedSchedules(session).available_doctors(str(service_id), target_date, turno)

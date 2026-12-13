"""SQLModel/SQLAlchemy repository and Unit of Work adapters for Services."""

from __future__ import annotations

import uuid
from datetime import timezone
from typing import List, Optional

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.data.models import HorarioAtencionDB, ServicioMedicoDB
from src.features.services.domain.exceptions import DuplicateServiceError
from src.features.services.domain.models import (
    DayOfWeekEnum,
    HorarioAtencion,
    ServicioMedico,
)
from src.features.services.domain.ports import (
    IScheduleRepository,
    IServiceRepository,
)


class SqlAlchemyServiceUnitOfWork(IServiceUnitOfWork):
    """Manages atomic PostgreSQL transactions for medical services."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def __enter__(self) -> IServiceUnitOfWork:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is not None:
            self.rollback()

    def commit(self) -> None:
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise DuplicateServiceError() from exc

    def rollback(self) -> None:
        self.session.rollback()


class SqlAlchemyServiceRepository(IServiceRepository):
    """Repository adapter backed by SQLModel/PostgreSQL."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _to_domain(db_service: ServicioMedicoDB) -> ServicioMedico:
        created_at = db_service.created_at
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        return ServicioMedico(
            id=db_service.id,
            nombre=db_service.nombre,
            descripcion=db_service.descripcion,
            requisitos=db_service.requisitos,
            is_active=db_service.is_active,
            created_at=created_at,
        )

    def save(self, service: ServicioMedico) -> None:
        """Persist or update a medical service logically (no hard deletes)."""
        statement = select(ServicioMedicoDB).where(ServicioMedicoDB.id == service.id)
        db_service = self.session.exec(statement).first()
        created_at = service.created_at
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)

        if db_service is None:
            db_service = ServicioMedicoDB(
                id=service.id,
                nombre=service.nombre,
                descripcion=service.descripcion,
                requisitos=service.requisitos,
                is_active=service.is_active,
                created_at=created_at,
            )
            self.session.add(db_service)
        else:
            db_service.nombre = service.nombre
            db_service.descripcion = service.descripcion
            db_service.requisitos = service.requisitos
            db_service.is_active = service.is_active

        try:
            self.session.flush()
        except IntegrityError as exc:
            self.session.rollback()
            raise DuplicateServiceError() from exc

    def find_by_id(self, service_id: str) -> Optional[ServicioMedico]:
        """Find a medical service by its identifier."""
        statement = select(ServicioMedicoDB).where(ServicioMedicoDB.id == service_id)
        db_service = self.session.exec(statement).first()
        if db_service is None:
            return None
        return self._to_domain(db_service)

    def lock_by_id(self, service_id: str) -> Optional[ServicioMedico]:
        statement = (
            select(ServicioMedicoDB).where(ServicioMedicoDB.id == service_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        row = self.session.exec(statement).first()
        return self._to_domain(row) if row is not None else None

    def find_by_name_insensitive(self, nombre: str) -> Optional[ServicioMedico]:
        """Find a medical service matching nombre case-insensitively."""
        normalized = nombre.strip().lower()
        statement = select(ServicioMedicoDB).where(
            sa.func.lower(ServicioMedicoDB.nombre) == normalized
        )
        db_service = self.session.exec(statement).first()
        if db_service is None:
            return None
        return self._to_domain(db_service)

    def list_all(self, active_only: bool = False) -> List[ServicioMedico]:
        """List medical services, optionally filtering to active ones only."""
        statement = select(ServicioMedicoDB)
        if active_only:
            statement = statement.where(ServicioMedicoDB.is_active.is_(True))
        statement = statement.order_by(ServicioMedicoDB.created_at.asc())
        return [self._to_domain(item) for item in self.session.exec(statement).all()]


class SqlAlchemyScheduleRepository(IScheduleRepository):
    """PostgreSQL adapter for HorarioAtencion persistence."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _to_domain(row: HorarioAtencionDB) -> HorarioAtencion:
        return HorarioAtencion(
            id=row.id,
            service_id=row.service_id,
            doctor_id=row.doctor_id,
            day_of_week=DayOfWeekEnum(row.day_of_week),
            start_time=row.start_time,
            end_time=row.end_time,
            max_tokens=row.max_tokens,
            effective_from=row.effective_from,
            effective_until=row.effective_until,
            is_active=row.is_active,
        )

    def get_by_doctor(self, doctor_id: uuid.UUID) -> List[HorarioAtencion]:
        statement = (
            select(HorarioAtencionDB)
            .where(
                HorarioAtencionDB.doctor_id == doctor_id,
                HorarioAtencionDB.is_active.is_(True),
            )
            .order_by(HorarioAtencionDB.day_of_week, HorarioAtencionDB.start_time)
        )
        return [self._to_domain(row) for row in self.session.exec(statement).all()]

    def get_for_doctor_and_day(
        self,
        doctor_id: uuid.UUID,
        day_of_week: DayOfWeekEnum,
    ) -> List[HorarioAtencion]:
        statement = (
            select(HorarioAtencionDB)
            .where(
                HorarioAtencionDB.doctor_id == doctor_id,
                HorarioAtencionDB.day_of_week == day_of_week.value,
                HorarioAtencionDB.is_active.is_(True),
            )
            .order_by(HorarioAtencionDB.start_time)
        )
        return [self._to_domain(row) for row in self.session.exec(statement).all()]

    def save_many(self, schedules: List[HorarioAtencion]) -> None:
        for block in schedules:
            existing = self.session.exec(
                select(HorarioAtencionDB).where(HorarioAtencionDB.id == block.id)
            ).first()
            if existing is None:
                self.session.add(
                    HorarioAtencionDB(
                        id=block.id,
                        service_id=block.service_id,
                        doctor_id=block.doctor_id,
                        day_of_week=block.day_of_week.value,
                        start_time=block.start_time,
                        end_time=block.end_time,
                        max_tokens=block.max_tokens,
                        effective_from=block.effective_from,
                        effective_until=block.effective_until,
                        is_active=block.is_active,
                    )
                )
            else:
                existing.service_id = block.service_id
                existing.day_of_week = block.day_of_week.value
                existing.effective_from = block.effective_from
                existing.effective_until = block.effective_until
                existing.start_time = block.start_time
                existing.end_time = block.end_time
                existing.max_tokens = block.max_tokens
                existing.is_active = block.is_active
        self.session.flush()

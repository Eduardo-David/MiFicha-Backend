"""SQLModel/SQLAlchemy repository and Unit of Work adapters for Services."""

from __future__ import annotations

from datetime import timezone
from typing import List, Optional

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.data.models import ServicioMedicoDB
from src.features.services.domain.exceptions import DuplicateServiceError
from src.features.services.domain.models import ServicioMedico
from src.features.services.domain.ports import IServiceRepository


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

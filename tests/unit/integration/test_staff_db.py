"""PostgreSQL integration tests for Staff User Management (B-010)."""

from __future__ import annotations

import uuid

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlmodel import Session

from src.core.config import Settings
from src.features.services.data.repositories import (
    SqlAlchemyServiceRepository,
    SqlAlchemyServiceUnitOfWork,
)
from src.features.services.domain.models import ServicioMedico
from src.features.users.application.manage_staff_use_cases import (
    CreateStaffAccountUseCase,
    ListStaffAccountsUseCase,
    UpdateStaffStatusUseCase,
)
from src.features.users.data.auth.bcrypt_hasher import BcryptPasswordHasher
from src.features.users.data.email_notifier import MockEmailService
from src.features.users.data.repositories import (
    SqlAlchemyUnitOfWork,
    SqlAlchemyUserRepository,
)


@pytest.fixture(scope="module")
def engine():
    db_engine = create_engine(Settings().DATABASE_URL)
    yield db_engine
    db_engine.dispose()


@pytest.fixture(scope="module")
def apply_migrations(engine):
    alembic_cfg = Config("alembic.ini")
    command.upgrade(alembic_cfg, "head")


@pytest.fixture(scope="function")
def session(engine, apply_migrations):
    with Session(engine) as sess:
        sess.execute(sa.text('TRUNCATE TABLE "user" CASCADE'))
        sess.execute(sa.text("TRUNCATE TABLE persona CASCADE"))
        sess.execute(sa.text("TRUNCATE TABLE device CASCADE"))
        sess.execute(sa.text("TRUNCATE TABLE servicio_medico CASCADE"))
        sess.commit()
        try:
            yield sess
        finally:
            sess.rollback()
            sess.execute(sa.text('TRUNCATE TABLE "user" CASCADE'))
            sess.execute(sa.text("TRUNCATE TABLE persona CASCADE"))
            sess.execute(sa.text("TRUNCATE TABLE device CASCADE"))
            sess.execute(sa.text("TRUNCATE TABLE servicio_medico CASCADE"))
            sess.commit()


def test_staff_doctor_lifecycle_in_postgres(session: Session) -> None:
    """Verify staff creation with specialty FK, listing, and logical inactivation in DB."""
    service_repo = SqlAlchemyServiceRepository(session)
    service_uow = SqlAlchemyServiceUnitOfWork(session)
    specialty_id = str(uuid.uuid4())
    with service_uow:
        service_repo.save(
            ServicioMedico(
                id=specialty_id,
                nombre="Pediatría",
                descripcion="Atención infantil",
                requisitos="Carnet",
            )
        )
        service_uow.commit()

    user_repo = SqlAlchemyUserRepository(session)
    user_uow = SqlAlchemyUnitOfWork(session)

    created = CreateStaffAccountUseCase(
        uow=user_uow,
        user_repo=user_repo,
        service_repo=service_repo,
        password_hasher=BcryptPasswordHasher(),
        email_service=MockEmailService(should_succeed=True),
    ).execute(
        full_name="Dr. Carlos Mendoza",
        email="carlos.postgres@mificha.com",
        role="doctor",
        especialidad_id=specialty_id,
        consultorio="  Consultorio 3  ",
    )

    assert created.persona_id is None
    assert created.especialidad_id == specialty_id
    assert created.email_status == "SENT"
    assert created.must_change_password is True

    active_doctors = ListStaffAccountsUseCase(user_repo).execute(
        role="doctor",
        is_active=True,
    )
    assert len(active_doctors) == 1
    assert active_doctors[0].id == created.id

    UpdateStaffStatusUseCase(uow=user_uow, user_repo=user_repo).execute(
        user_id=created.id,
        is_active=False,
    )

    persisted = user_repo.find_by_id(created.id)
    assert persisted is not None
    assert persisted.consultorio == "Consultorio 3"
    assert persisted.is_active is False
    assert ListStaffAccountsUseCase(user_repo).execute(role="doctor", is_active=True) == []

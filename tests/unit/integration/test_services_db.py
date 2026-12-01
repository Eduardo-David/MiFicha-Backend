"""PostgreSQL integration tests for ServicioMedicoDB and SqlAlchemyServiceRepository."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlmodel import Session, select

from src.core.config import Settings
from src.features.services.application.services_use_cases import (
    CreateServiceUseCase,
    ListServicesUseCase,
    UpdateServiceStatusUseCase,
)
from src.features.services.data.models import ServicioMedicoDB
from src.features.services.data.repositories import (
    SqlAlchemyServiceRepository,
    SqlAlchemyServiceUnitOfWork,
)
from src.features.services.domain.exceptions import DuplicateServiceError
from src.features.services.domain.models import ServicioMedico


@pytest.fixture(scope="module")
def engine():
    settings = Settings()
    db_engine = create_engine(settings.DATABASE_URL)
    yield db_engine
    db_engine.dispose()


@pytest.fixture(scope="module")
def apply_migrations(engine):
    alembic_cfg = Config("alembic.ini")
    command.upgrade(alembic_cfg, "head")


@pytest.fixture(scope="function")
def session(engine, apply_migrations):
    with Session(engine) as sess:
        sess.execute(sa.text("TRUNCATE TABLE servicio_medico CASCADE"))
        sess.commit()
        try:
            yield sess
        finally:
            sess.rollback()
            sess.execute(sa.text("TRUNCATE TABLE servicio_medico CASCADE"))
            sess.commit()


def test_create_list_and_logical_inactivation_in_postgres(session: Session) -> None:
    """Verify full PostgreSQL round-trip for CU-02 without physical deletion (RN-02)."""
    repo = SqlAlchemyServiceRepository(session)
    uow = SqlAlchemyServiceUnitOfWork(session)

    create_uc = CreateServiceUseCase(service_repo=repo, uow=uow)
    list_uc = ListServicesUseCase(service_repo=repo)
    status_uc = UpdateServiceStatusUseCase(service_repo=repo, uow=uow)

    pediatria = create_uc.execute(
        nombre="Pediatría",
        descripcion="Atención médica infantil",
        requisitos="Carnet de vacunación",
    )
    odontologia = create_uc.execute(
        nombre="Odontología",
        descripcion="Atención odontológica general",
        requisitos="Cédula de identidad",
    )

    assert len(list_uc.execute(active_only=False)) == 2
    assert len(list_uc.execute(active_only=True)) == 2

    inactivated = status_uc.execute(service_id=odontologia.id, is_active=False)
    assert inactivated.is_active is False

    active_catalog = list_uc.execute(active_only=True)
    assert [s.id for s in active_catalog] == [pediatria.id]

    # RN-02: row remains in PostgreSQL after inactivation
    db_row = session.exec(
        select(ServicioMedicoDB).where(ServicioMedicoDB.id == odontologia.id)
    ).first()
    assert db_row is not None
    assert db_row.is_active is False


def test_postgres_unique_index_rejects_case_insensitive_duplicate(
    session: Session,
) -> None:
    """PostgreSQL functional unique index enforces case-insensitive uniqueness (E1)."""
    repo = SqlAlchemyServiceRepository(session)
    repo.save(
        ServicioMedico(
            id="serv-1",
            nombre="Cardiología",
            descripcion="Atención cardiovascular",
            requisitos="Orden médica",
        )
    )
    session.commit()

    duplicate = ServicioMedico(
        id="serv-2",
        nombre="cardiología",
        descripcion="Otra descripción",
        requisitos="Otros requisitos",
    )
    with pytest.raises(DuplicateServiceError):
        repo.save(duplicate)

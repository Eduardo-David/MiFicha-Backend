"""PostgreSQL concurrency and pessimistic locking tests for B-002."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, time

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlmodel import Session

from src.core.config import Settings
from src.features.appointments.application.ports import (
    DailyScheduleConfig,
    IScheduleQuotaProvider,
)
from src.features.appointments.application.reserve_token_use_case import (
    ReserveTokenUseCase,
)
from src.features.appointments.data.repositories import (
    SqlAlchemyAppointmentUnitOfWork,
    SqlAlchemySanctionRepository,
    SqlAlchemyTokenRepository,
)
from src.features.appointments.data.websocket_notifier import WebSocketQueueNotifier
from src.features.appointments.domain.exceptions import CuposAgotadosError
from src.features.services.data.repositories import (
    SqlAlchemyServiceRepository,
    SqlAlchemyServiceUnitOfWork,
)
from src.features.services.domain.models import ServicioMedico
from src.features.users.data.repositories import SqlAlchemyUnitOfWork, SqlAlchemyUserRepository
from src.features.users.domain.models import User


class _FixedScheduleProvider(IScheduleQuotaProvider):
    def __init__(self, max_tokens: int) -> None:
        self.max_tokens = max_tokens

    def get_daily_config(
        self, service_id: str, doctor_id: uuid.UUID, target_date: date
    ) -> DailyScheduleConfig:
        return DailyScheduleConfig(start_time=time(8, 0), max_tokens=self.max_tokens)


@pytest.fixture(scope="module")
def engine():
    db_engine = create_engine(Settings().DATABASE_URL, pool_size=10, max_overflow=10)
    yield db_engine
    db_engine.dispose()


@pytest.fixture(scope="module")
def apply_migrations(engine):
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture(scope="function")
def clean_db(engine, apply_migrations):
    def _truncate() -> None:
        with Session(engine) as sess:
            sess.execute(sa.text("TRUNCATE TABLE sancion_paciente CASCADE"))
            sess.execute(sa.text("TRUNCATE TABLE ficha_medica CASCADE"))
            sess.execute(sa.text("TRUNCATE TABLE cola_diaria CASCADE"))
            sess.execute(sa.text('TRUNCATE TABLE "user" CASCADE'))
            sess.execute(sa.text("TRUNCATE TABLE persona CASCADE"))
            sess.execute(sa.text("TRUNCATE TABLE device CASCADE"))
            sess.execute(sa.text("TRUNCATE TABLE servicio_medico CASCADE"))
            sess.commit()

    _truncate()
    try:
        yield engine
    finally:
        _truncate()


def _seed_service_doctor_and_patients(
    engine, num_patients: int
) -> tuple[uuid.UUID, uuid.UUID, list[uuid.UUID]]:
    service_id = uuid.uuid4()
    doctor_id = uuid.uuid4()
    patient_ids = [uuid.uuid4() for _ in range(num_patients)]

    with Session(engine) as sess:
        svc_uow = SqlAlchemyServiceUnitOfWork(sess)
        with svc_uow:
            SqlAlchemyServiceRepository(sess).save(
                ServicioMedico(
                    id=str(service_id),
                    nombre="Pediatría",
                    descripcion="Atención infantil",
                    requisitos="Carnet",
                )
            )
            svc_uow.commit()

        user_uow = SqlAlchemyUnitOfWork(sess)
        user_repo = SqlAlchemyUserRepository(sess)
        with user_uow:
            user_repo.save(
                User(
                    id=doctor_id,
                    persona_id=None,
                    email="conc-doc@mificha.com",
                    password_hash="h",
                    role="doctor",
                    full_name="Dr. Concurrencia",
                    especialidad_id=str(service_id),
                )
            )
            for idx, pid in enumerate(patient_ids):
                user_repo.save(
                    User(
                        id=pid,
                        persona_id=None,
                        email=f"conc-p{idx}@mificha.com",
                        password_hash="h",
                        role="patient",
                    )
                )
            user_uow.commit()

    return service_id, doctor_id, patient_ids


def test_concurrent_reservations_issue_gapless_unique_numbers_in_postgres(
    clean_db,
) -> None:
    """BDD Scenario 5: 5 simultaneous requests produce strictly unique 1..5 tokens."""
    engine = clean_db
    service_id, doctor_id, patient_ids = _seed_service_doctor_and_patients(engine, 5)
    target = date(2026, 12, 5)
    barrier = threading.Barrier(5)
    notifier = WebSocketQueueNotifier()

    def _worker(patient_id: uuid.UUID) -> int:
        barrier.wait(timeout=10)
        with Session(engine) as sess:
            use_case = ReserveTokenUseCase(
                uow=SqlAlchemyAppointmentUnitOfWork(sess),
                token_repo=SqlAlchemyTokenRepository(sess),
                sanction_repo=SqlAlchemySanctionRepository(sess),
                service_repo=SqlAlchemyServiceRepository(sess),
                user_repo=SqlAlchemyUserRepository(sess),
                queue_notifier=notifier,
                schedule_provider=_FixedScheduleProvider(max_tokens=16),
            )
            result = use_case.execute(patient_id, service_id, doctor_id, target)
            return result["token_number"]

    with ThreadPoolExecutor(max_workers=5) as pool:
        numbers = list(pool.map(_worker, patient_ids))

    assert sorted(numbers) == [1, 2, 3, 4, 5]


def test_concurrent_quota_enforcement_in_postgres(clean_db) -> None:
    """Under concurrency, max_quota=2 lets exactly 2 succeed and rejects 2 with E3."""
    engine = clean_db
    service_id, doctor_id, patient_ids = _seed_service_doctor_and_patients(engine, 4)
    target = date(2026, 12, 5)
    barrier = threading.Barrier(4)
    notifier = WebSocketQueueNotifier()

    def _worker(patient_id: uuid.UUID) -> str:
        barrier.wait(timeout=10)
        with Session(engine) as sess:
            use_case = ReserveTokenUseCase(
                uow=SqlAlchemyAppointmentUnitOfWork(sess),
                token_repo=SqlAlchemyTokenRepository(sess),
                sanction_repo=SqlAlchemySanctionRepository(sess),
                service_repo=SqlAlchemyServiceRepository(sess),
                user_repo=SqlAlchemyUserRepository(sess),
                queue_notifier=notifier,
                schedule_provider=_FixedScheduleProvider(max_tokens=2),
            )
            try:
                res = use_case.execute(patient_id, service_id, doctor_id, target)
                return f"ok:{res['token_number']}"
            except CuposAgotadosError:
                return "full"

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(_worker, patient_ids))

    issued = sorted(o for o in outcomes if o.startswith("ok:"))
    rejected = [o for o in outcomes if o == "full"]
    assert issued == ["ok:1", "ok:2"]
    assert len(rejected) == 2

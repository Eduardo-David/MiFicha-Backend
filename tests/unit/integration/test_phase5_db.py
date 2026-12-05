"""PostgreSQL DB integration tests for Fase 5 Appeals & Resolution (B-008 & B-009)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlmodel import Session

from src.core.config import Settings
from src.features.appointments.application.resolve_appeal_use_case import (
    ListPendingAppealsUseCase,
    ResolveAppealUseCase,
)
from src.features.appointments.application.submit_appeal_use_case import (
    SubmitAppealUseCase,
)
from src.features.appointments.data.media_storage import LocalStorageService
from src.features.appointments.data.push_notifier import (
    MockPushNotificationService,
    SqlAlchemyDeviceLookup,
)
from src.features.appointments.data.repositories import (
    SqlAlchemyAppealRepository,
    SqlAlchemyAppointmentUnitOfWork,
    SqlAlchemySanctionRepository,
)
from src.features.appointments.domain.exceptions import ImpugnacionDuplicadaError
from src.features.appointments.domain.models import EstadoImpugnacion, SancionPaciente
from src.features.users.data.models import Device as DeviceDB
from src.features.users.data.repositories import SqlAlchemyUnitOfWork, SqlAlchemyUserRepository
from src.features.users.domain.models import User


@pytest.fixture(scope="module")
def engine():
    db_engine = create_engine(Settings().DATABASE_URL)
    yield db_engine
    db_engine.dispose()


@pytest.fixture(scope="module")
def apply_migrations(engine):
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture(scope="function")
def clean_db(engine, apply_migrations):
    def _truncate() -> None:
        with Session(engine) as sess:
            sess.execute(sa.text("TRUNCATE TABLE impugnacion_sancion CASCADE"))
            sess.execute(sa.text("TRUNCATE TABLE sancion_paciente CASCADE"))
            sess.execute(sa.text("TRUNCATE TABLE ficha_medica CASCADE"))
            sess.execute(sa.text("TRUNCATE TABLE cola_diaria CASCADE"))
            sess.execute(sa.text("TRUNCATE TABLE horario_atencion CASCADE"))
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


def test_postgres_appeal_submit_partial_unique_guard_and_admin_atomic_clear(clean_db, tmp_path: Path):
    with Session(clean_db) as session:
        user_repo = SqlAlchemyUserRepository(session)
        user_uow = SqlAlchemyUnitOfWork(session)
        sanction_repo = SqlAlchemySanctionRepository(session)
        appeal_repo = SqlAlchemyAppealRepository(session)
        appt_uow = SqlAlchemyAppointmentUnitOfWork(session)

        patient_id = uuid.uuid4()
        with user_uow:
            user_repo.save(User(id=patient_id, email="pat@test.com", password_hash="x", role="patient", is_active=True, persona_id=None))
            session.add(DeviceDB(android_id="android-appeal-1", user_id=patient_id))
            user_uow.commit()

        now = datetime.now(timezone.utc)
        sanction = SancionPaciente(
            paciente_id=patient_id,
            appointment_id=None,
            start_time=now - timedelta(hours=2),
            expires_at=now + timedelta(hours=46),
        )
        with appt_uow:
            sanction_repo.save(sanction)
            appt_uow.commit()

        submit_uc = SubmitAppealUseCase(
            uow=appt_uow,
            sanction_repo=sanction_repo,
            appeal_repo=appeal_repo,
            media_storage=LocalStorageService(base_dir=tmp_path),
        )
        sub_res = submit_uc.execute(
            sanction_id=sanction.id,
            paciente_id=patient_id,
            motivo="Medical emergency certificate proof",
            file_content=b"jpeg-evidence",
            filename="cert.jpg",
            content_type="image/jpeg",
            current_time=now,
        )
        appeal_id = sub_res["appeal_id"]

        # Duplicate pending appeal raises ImpugnacionDuplicadaError
        with pytest.raises(ImpugnacionDuplicadaError):
            submit_uc.execute(
                sanction_id=sanction.id,
                paciente_id=patient_id,
                motivo="Second appeal attempt",
                file_content=b"jpeg-evidence",
                filename="cert2.jpg",
                content_type="image/jpeg",
                current_time=now,
            )

        assert len(ListPendingAppealsUseCase(appeal_repo).execute()) == 1

        # Admin approves -> atomically sets appeal APROBADA & sanction is_active=False
        push = MockPushNotificationService()
        resolve_uc = ResolveAppealUseCase(
            uow=appt_uow,
            appeal_repo=appeal_repo,
            sanction_repo=sanction_repo,
            push_service=push,
            device_lookup=SqlAlchemyDeviceLookup(session),
        )
        res = asyncio.run(resolve_uc.execute(appeal_id=appeal_id, decision="APPROVED", current_time=now))
        assert res["sanction_cleared"] is True

        refreshed_sanction = sanction_repo.find_by_id(sanction.id)
        refreshed_appeal = appeal_repo.find_by_id(appeal_id)
        assert refreshed_sanction.is_active is False
        assert refreshed_appeal.estado == EstadoImpugnacion.APROBADA
        assert len(push.sent_notifications) == 1

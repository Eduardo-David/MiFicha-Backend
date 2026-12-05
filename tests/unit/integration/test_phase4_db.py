"""PostgreSQL DB integration tests for Fase 4 (B-006 & B-007)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlmodel import Session

from src.core.config import Settings
from src.features.appointments.application.consultation_flow_use_case import (
    ConsultationFlowUseCase,
)
from src.features.appointments.application.get_sanction_status_use_case import (
    GetSanctionStatusUseCase,
)
from src.features.appointments.application.handlers.apply_sanction_handler import (
    ApplySanctionHandler,
    InProcessAbsenceEventPublisher,
)
from src.features.appointments.data.push_notifier import (
    MockPushNotificationService,
    SqlAlchemyDeviceLookup,
)
from src.features.appointments.data.repositories import (
    SqlAlchemyAppointmentUnitOfWork,
    SqlAlchemySanctionRepository,
    SqlAlchemyTokenRepository,
)
from src.features.appointments.data.websocket_notifier import WebSocketQueueNotifier
from src.features.appointments.domain.events import InasistenciaRegistradaEvent
from src.features.appointments.domain.exceptions import DuplicateSanctionEventError
from src.features.appointments.domain.models import EstadoFicha, FichaMedica
from src.features.services.data.repositories import (
    SqlAlchemyServiceRepository,
    SqlAlchemyServiceUnitOfWork,
)
from src.features.services.domain.models import ServicioMedico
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


def test_postgres_consultation_absence_sanction_idempotency_and_additive_extension(clean_db):
    with Session(clean_db) as session:
        service_repo = SqlAlchemyServiceRepository(session)
        service_uow = SqlAlchemyServiceUnitOfWork(session)
        user_repo = SqlAlchemyUserRepository(session)
        user_uow = SqlAlchemyUnitOfWork(session)
        token_repo = SqlAlchemyTokenRepository(session)
        sanction_repo = SqlAlchemySanctionRepository(session)
        appt_uow = SqlAlchemyAppointmentUnitOfWork(session)

        service = ServicioMedico(nombre="Medicina Interna", descripcion="Adultos", requisitos="DNI")
        doctor_id = uuid.uuid4()
        patient_id = uuid.uuid4()

        with service_uow:
            service_repo.save(service)
            service_uow.commit()
        with user_uow:
            user_repo.save(User(id=doctor_id, email="doc@hospital.com", password_hash="x", role="doctor", is_active=True, persona_id=None))
            user_repo.save(User(id=patient_id, email="pat@test.com", password_hash="x", role="patient", is_active=True, persona_id=None))
            session.add(DeviceDB(android_id="android-pg-1", user_id=patient_id))
            user_uow.commit()

        now = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
        tok1 = FichaMedica(
            paciente_id=patient_id,
            service_id=service.id,
            doctor_id=doctor_id,
            target_date=date(2026, 12, 5),
            token_number=1,
            estimated_time=now,
        )
        tok2 = FichaMedica(
            paciente_id=patient_id,
            service_id=service.id,
            doctor_id=doctor_id,
            target_date=date(2026, 12, 6),
            token_number=1,
            estimated_time=now + timedelta(days=1),
        )
        with appt_uow:
            token_repo.save(tok1)
            token_repo.save(tok2)
            appt_uow.commit()

        push = MockPushNotificationService()
        sanction_handler = ApplySanctionHandler(appt_uow, sanction_repo, push, SqlAlchemyDeviceLookup(session))
        flow_uc = ConsultationFlowUseCase(
            uow=appt_uow,
            token_repo=token_repo,
            queue_notifier=WebSocketQueueNotifier(),
            absence_publisher=InProcessAbsenceEventPublisher(sanction_handler),
        )

        # Doctor calls tok1, waits 11 min, marks absent -> triggers 48h sanction
        asyncio.run(flow_uc.call_patient(tok1.id, doctor_id, "doctor", current_time=now))
        asyncio.run(flow_uc.mark_absent(tok1.id, doctor_id, "doctor", current_time=now + timedelta(minutes=11)))

        refreshed_1 = token_repo.find_by_id(tok1.id)
        assert refreshed_1.estado == EstadoFicha.NO_ATENDIDO
        first_sanction = sanction_repo.find_active_for_patient(patient_id, current_time=now + timedelta(minutes=12))
        assert first_sanction is not None
        assert first_sanction.expires_at == now + timedelta(minutes=11) + timedelta(hours=48)

        # Idempotent re-delivery does not duplicate or alter dates
        dup = asyncio.run(
            sanction_handler.handle(
                InasistenciaRegistradaEvent(paciente_id=patient_id, appointment_id=tok1.id, timestamp=now + timedelta(minutes=11))
            )
        )
        assert dup is None

        # Direct duplicate insert via repository hits PostgreSQL UNIQUE(appointment_id) -> DuplicateSanctionEventError
        with pytest.raises(DuplicateSanctionEventError):
            with appt_uow:
                sanction_repo.save(first_sanction.__class__(
                    paciente_id=patient_id,
                    appointment_id=tok1.id,
                    start_time=now,
                    expires_at=now + timedelta(hours=48),
                ))
                appt_uow.commit()

        # Second absence on day 2 extends sanction additively by +48h
        t2 = now + timedelta(days=1)
        asyncio.run(flow_uc.call_patient(tok2.id, doctor_id, "doctor", current_time=t2))
        asyncio.run(flow_uc.mark_absent(tok2.id, doctor_id, "doctor", current_time=t2 + timedelta(minutes=11)))

        status_res = GetSanctionStatusUseCase(sanction_repo).execute(patient_id, current_time=t2 + timedelta(minutes=12))
        assert status_res["has_active_sanction"] is True
        assert status_res["expires_at"] == first_sanction.expires_at + timedelta(hours=48)
        assert len(push.sent_notifications) == 2

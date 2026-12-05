"""PostgreSQL DB integration tests for Fase 3 (B-003, B-004, B-005)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, datetime, time, timezone

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlmodel import Session

from src.core.config import Settings
from src.features.appointments.application.cancel_token_use_case import CancelTokenUseCase
from src.features.appointments.application.configure_alert_use_case import ConfigureAlertUseCase
from src.features.appointments.application.handlers.check_alerts_handler import (
    CheckProximityAlertsHandler,
)
from src.features.appointments.data.push_notifier import (
    MockPushNotificationService,
    SqlAlchemyDeviceLookup,
)
from src.features.appointments.data.repositories import (
    SqlAlchemyAppointmentUnitOfWork,
    SqlAlchemyTokenRepository,
)
from src.features.appointments.data.schedule_provider import ScheduleRepositoryQuotaProvider
from src.features.appointments.data.websocket_notifier import WebSocketQueueNotifier
from src.features.appointments.domain.models import EstadoFicha, FichaMedica
from src.features.services.application.configure_schedule_use_case import (
    ConfigureScheduleUseCase,
)
from src.features.services.presentation.schedules_routes import (
    AppointmentActiveReservationChecker,
)
from src.features.services.data.repositories import (
    SqlAlchemyScheduleRepository,
    SqlAlchemyServiceRepository,
    SqlAlchemyServiceUnitOfWork,
)
from src.features.services.domain.exceptions import AgendaConReservasError
from src.features.services.domain.models import DayOfWeekEnum, ServicioMedico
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


def test_postgres_schedule_persistence_quota_and_active_booking_guard(clean_db):
    with Session(clean_db) as session:
        user_repo = SqlAlchemyUserRepository(session)
        user_uow = SqlAlchemyUnitOfWork(session)
        service_repo = SqlAlchemyServiceRepository(session)
        service_uow = SqlAlchemyServiceUnitOfWork(session)
        schedule_repo = SqlAlchemyScheduleRepository(session)
        checker = AppointmentActiveReservationChecker(session)
        token_repo = SqlAlchemyTokenRepository(session)

        service = ServicioMedico(nombre="Oftalmología", descripcion="Ojos", requisitos="DNI")
        doctor_id = uuid.uuid4()
        patient_id = uuid.uuid4()
        with user_uow:
            user_repo.save(
                User(
                    id=doctor_id,
                    email="oftalmo@hospital.com",
                    password_hash="x",
                    role="doctor",
                    is_active=True,
                    persona_id=None,
                )
            )
            user_repo.save(
                User(
                    id=patient_id,
                    email="patient@test.com",
                    password_hash="x",
                    role="patient",
                    is_active=True,
                    persona_id=None,
                )
            )
            user_uow.commit()
        with service_uow:
            service_repo.save(service)
            service_uow.commit()

        uc = ConfigureScheduleUseCase(
            uow=service_uow,
            schedule_repo=schedule_repo,
            service_repo=service_repo,
            user_repo=user_repo,
            reservation_checker=checker,
        )
        res = uc.execute(
            caller_id=doctor_id,
            caller_role="doctor",
            service_id=uuid.UUID(service.id),
            doctor_id=doctor_id,
            schedule_blocks=[
                {
                    "day_of_week": "MONDAY",
                    "start_time": time(9, 30),
                    "end_time": time(11, 30),
                    "max_tokens": 6,
                }
            ],
        )
        assert res["active_schedules_count"] == 1

        quota = ScheduleRepositoryQuotaProvider(schedule_repo).get_daily_config(
            service.id, doctor_id, date(2026, 6, 15)  # Monday
        )
        assert quota.start_time == time(9, 30)
        assert quota.max_tokens == 6

        # Insert an active EN_ESPERA token on a Monday (2026-06-15) -> blocks modifying MONDAY schedule
        appt_uow = SqlAlchemyAppointmentUnitOfWork(session)
        with appt_uow:
            token_repo.save(
                FichaMedica(
                    paciente_id=patient_id,
                    service_id=service.id,
                    doctor_id=doctor_id,
                    target_date=date(2026, 6, 15),
                    token_number=1,
                    estimated_time=datetime.combine(date(2026, 6, 15), time(9, 30), tzinfo=timezone.utc),
                )
            )
            appt_uow.commit()

        with pytest.raises(AgendaConReservasError):
            uc.execute(
                caller_id=doctor_id,
                caller_role="doctor",
                service_id=uuid.UUID(service.id),
                doctor_id=doctor_id,
                schedule_blocks=[
                    {
                        "day_of_week": "MONDAY",
                        "start_time": time(14, 0),
                        "end_time": time(16, 0),
                        "max_tokens": 4,
                    }
                ],
            )


def test_postgres_cancel_and_proximity_alert_round_trip(clean_db):
    with Session(clean_db) as session:
        service_repo = SqlAlchemyServiceRepository(session)
        service_uow = SqlAlchemyServiceUnitOfWork(session)
        token_repo = SqlAlchemyTokenRepository(session)
        appt_uow = SqlAlchemyAppointmentUnitOfWork(session)
        user_uow = SqlAlchemyUnitOfWork(session)
        user_repo = SqlAlchemyUserRepository(session)

        service = ServicioMedico(nombre="Traumatología", descripcion="Huesos", requisitos="DNI")
        doctor_id = uuid.uuid4()
        patients = [uuid.uuid4() for _ in range(4)]

        with service_uow:
            service_repo.save(service)
            service_uow.commit()
        with user_uow:
            user_repo.save(
                User(
                    id=doctor_id,
                    email="trauma@hospital.com",
                    password_hash="x",
                    role="doctor",
                    is_active=True,
                    persona_id=None,
                )
            )
            for idx, pid in enumerate(patients):
                user_repo.save(
                    User(
                        id=pid,
                        email=f"p{idx}@test.com",
                        password_hash="x",
                        role="patient",
                        is_active=True,
                        persona_id=None,
                    )
                )
                session.add(DeviceDB(android_id=f"android-{idx}", user_id=pid))
            user_uow.commit()

        target = date(2026, 6, 16)
        tokens = []
        with appt_uow:
            for idx, pid in enumerate(patients, start=1):
                tok = FichaMedica(
                    paciente_id=pid,
                    service_id=service.id,
                    doctor_id=doctor_id,
                    target_date=target,
                    token_number=idx,
                    estimated_time=datetime.combine(target, time(8, 0), tzinfo=timezone.utc),
                )
                token_repo.save(tok)
                tokens.append(tok)
            appt_uow.commit()

        push_service = MockPushNotificationService()
        device_lookup = SqlAlchemyDeviceLookup(session)
        alert_uc = ConfigureAlertUseCase(appt_uow, token_repo, push_service, device_lookup)

        # Patient 4 configures alert for threshold=2 (currently 3 ahead) -> CONFIGURED
        cfg_res = asyncio.run(alert_uc.execute(tokens[3].id, patients[3], threshold_tokens=2))
        assert cfg_res["alert_status"] == "CONFIGURED"

        # Patient 3 cancels (2 ahead -> allowed) -> queue shifts -> patient 4 alert dispatches!
        alerts_handler = CheckProximityAlertsHandler(appt_uow, token_repo, push_service, device_lookup)
        cancel_uc = CancelTokenUseCase(
            uow=appt_uow,
            token_repo=token_repo,
            queue_notifier=WebSocketQueueNotifier(),
            alerts_handler=alerts_handler,
        )
        cancel_res = cancel_uc.execute(token_id=tokens[2].id, paciente_id=patients[2])
        assert cancel_res["status"] == "CANCELADA_POR_USUARIO"

        refreshed_t3 = token_repo.find_by_id(tokens[2].id)
        refreshed_t4 = token_repo.find_by_id(tokens[3].id)
        assert refreshed_t3.estado == EstadoFicha.CANCELADA_POR_USUARIO
        assert refreshed_t4.alerta_enviada is True

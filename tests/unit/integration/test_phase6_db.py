"""PostgreSQL DB integration tests for Fase 6 Management Reports (B-011)."""

from __future__ import annotations

import io
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlmodel import Session

from src.core.config import Settings
from src.features.appointments.data.repositories import (
    SqlAlchemyAppointmentUnitOfWork,
    SqlAlchemyTokenRepository,
)
from src.features.appointments.domain.models import EstadoFicha, FichaMedica
from src.features.reports.application.generate_reports_use_case import (
    GenerateReportsUseCase,
)
from src.features.reports.data.analytics_repository import SqlAlchemyAnalyticsRepository
from src.features.reports.data.excel_generator import OpenpyxlReportExporter
from src.features.reports.data.ml_predictor import SklearnWaitTimePredictor
from src.features.services.data.repositories import (
    SqlAlchemyServiceRepository,
    SqlAlchemyServiceUnitOfWork,
)
from src.features.services.domain.models import ServicioMedico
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


def test_postgres_sql_aggregation_ml_forecast_and_xlsx_export(clean_db):
    with Session(clean_db) as session:
        service_repo = SqlAlchemyServiceRepository(session)
        service_uow = SqlAlchemyServiceUnitOfWork(session)
        user_repo = SqlAlchemyUserRepository(session)
        user_uow = SqlAlchemyUnitOfWork(session)
        token_repo = SqlAlchemyTokenRepository(session)
        appt_uow = SqlAlchemyAppointmentUnitOfWork(session)

        ped = ServicioMedico(nombre="Pediatría", descripcion="Infantil", requisitos="DNI")
        card = ServicioMedico(nombre="Cardiología", descripcion="Corazón", requisitos="DNI")
        doc_id = uuid.uuid4()
        patients = [uuid.uuid4() for _ in range(4)]

        with service_uow:
            service_repo.save(ped)
            service_repo.save(card)
            service_uow.commit()
        with user_uow:
            user_repo.save(User(id=doc_id, email="doc@hospital.com", password_hash="x", role="doctor", is_active=True, persona_id=None))
            for idx, pid in enumerate(patients):
                user_repo.save(User(id=pid, email=f"p{idx}@test.com", password_hash="x", role="patient", is_active=True, persona_id=None))
            user_uow.commit()

        t0 = datetime(2026, 11, 10, 8, 0, tzinfo=timezone.utc)
        rows_to_insert = [
            FichaMedica(paciente_id=patients[0], service_id=ped.id, doctor_id=doc_id, target_date=date(2026, 11, 10), token_number=1, estimated_time=t0, estado=EstadoFicha.ATENDIDO, created_at=t0, called_at=t0 + timedelta(minutes=10)),
            FichaMedica(paciente_id=patients[1], service_id=ped.id, doctor_id=doc_id, target_date=date(2026, 11, 10), token_number=2, estimated_time=t0, estado=EstadoFicha.ATENDIDO, created_at=t0 + timedelta(hours=1), called_at=t0 + timedelta(hours=1, minutes=20)),
            FichaMedica(paciente_id=patients[2], service_id=card.id, doctor_id=doc_id, target_date=date(2026, 11, 11), token_number=1, estimated_time=t0, estado=EstadoFicha.NO_ATENDIDO, created_at=t0 + timedelta(days=1), called_at=t0 + timedelta(days=1, minutes=30)),
            FichaMedica(paciente_id=patients[3], service_id=card.id, doctor_id=doc_id, target_date=date(2026, 11, 12), token_number=1, estimated_time=t0, estado=EstadoFicha.EN_ESPERA, created_at=t0 + timedelta(days=2), called_at=None),
        ]
        with appt_uow:
            for item in rows_to_insert:
                token_repo.save(item)
            appt_uow.commit()

        uc = GenerateReportsUseCase(
            analytics_repo=SqlAlchemyAnalyticsRepository(session),
            predictor=SklearnWaitTimePredictor(),
            exporter=OpenpyxlReportExporter(),
        )
        summary = uc.get_summary(date(2026, 11, 1), date(2026, 11, 30))
        assert summary.indicators.total_issued_tokens == 4
        assert summary.indicators.total_attended == 2
        assert summary.indicators.total_absent == 1
        assert summary.wait_prediction.called_sample_size == 3
        assert summary.wait_prediction.avg_wait_time_minutes == 20.0
        assert summary.wait_prediction.ml_predicted_wait_time_minutes >= 0.0

        # Filter by single specialty
        ped_only = uc.get_summary(date(2026, 11, 1), date(2026, 11, 30), service_id=uuid.UUID(ped.id))
        assert ped_only.indicators.total_issued_tokens == 2
        assert ped_only.wait_prediction.avg_wait_time_minutes == 15.0

        xlsx = uc.export_excel(date(2026, 11, 1), date(2026, 11, 30))
        wb = load_workbook(io.BytesIO(xlsx))
        assert "Reporte Gerencial" in wb.sheetnames

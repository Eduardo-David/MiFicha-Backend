"""API integration tests for Management Reports & Excel Export (CU-12 / B-011)."""

from __future__ import annotations

import io
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlmodel import Session, create_engine

from src.features.appointments.data.models import FichaMedicaDB
from src.features.reports.data.analytics_repository import SqlAlchemyAnalyticsRepository
from src.features.services.data.models import ServicioMedicoDB

from src.features.reports.data.ml_predictor import SklearnWaitTimePredictor
from src.features.reports.domain.models import TokenAnalyticsRow
from src.features.reports.domain.ports import IAnalyticsRepository
from src.features.reports.presentation.routes import get_analytics_repository, get_wait_time_predictor
from src.features.users.data.auth.jwt_service import PyJWTTokenService
from src.features.users.domain.models import User
from src.features.users.domain.ports import IUserRepository
from src.features.users.presentation.routes import get_user_repository
from src.main import app


class _UserRepo(IUserRepository):
    def __init__(self) -> None:
        self.users: Dict[uuid.UUID, User] = {}

    def save(self, user: User) -> None:
        self.users[user.id] = user

    def find_by_id(self, user_id: uuid.UUID) -> Optional[User]:
        return self.users.get(user_id)

    def find_by_email(self, email: str) -> Optional[User]:
        return None

    def delete(self, user_id: uuid.UUID) -> None:
        self.users.pop(user_id, None)


class _AnalyticsRepo(IAnalyticsRepository):
    def __init__(self) -> None:
        self.rows: List[TokenAnalyticsRow] = []

    def fetch_tokens_in_range(
        self,
        start_date: date,
        end_date: date,
        service_id: Optional[str] = None,
        date_basis: str = "created_at",
    ) -> List[TokenAnalyticsRow]:
        return [
            r
            for r in self.rows
            if start_date <= (r.target_date if date_basis == "target_date" else r.created_at.date()) <= end_date
            and (service_id is None or r.service_id == service_id)
        ]


@pytest.fixture()
def env(tmp_path):
    user_repo = _UserRepo()
    analytics_repo = _AnalyticsRepo()
    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_analytics_repository] = lambda: analytics_repo

    model_path = tmp_path / "models" / "wait_time_model.joblib"
    predictor = SklearnWaitTimePredictor(model_path)
    app.dependency_overrides[get_wait_time_predictor] = lambda: predictor

    yield {
        "model_path": model_path,
        "client": TestClient(app),
        "jwt": PyJWTTokenService(),
        "user_repo": user_repo,
        "analytics_repo": analytics_repo,
    }
    app.dependency_overrides.clear()


def _seed_user(repo: _UserRepo, jwt: PyJWTTokenService, role: str, email: str) -> dict:
    user = User(id=uuid.uuid4(), email=email, password_hash="x", role=role, is_active=True)
    repo.save(user)
    tok = jwt.create_access_token({"sub": str(user.id), "email": email, "role": role})
    return {"Authorization": f"Bearer {tok}"}


def test_bdd1_and_bdd2_summary_report_and_uncalled_null_guard(env):
    admin_headers = _seed_user(env["user_repo"], env["jwt"], "admin", "admin@hospital.com")
    ped_id = str(uuid.uuid4())
    t0 = datetime(2026, 11, 10, 8, 0, tzinfo=timezone.utc)
    env["analytics_repo"].rows = [
        TokenAnalyticsRow(ped_id, "Pediatría", date(2026, 11, 10), "ATENDIDO", t0, t0 + timedelta(minutes=12)),
        TokenAnalyticsRow(ped_id, "Pediatría", date(2026, 11, 11), "ATENDIDO", t0 + timedelta(days=1), t0 + timedelta(days=1, minutes=18)),
        TokenAnalyticsRow(ped_id, "Pediatría", date(2026, 11, 12), "NO_ATENDIDO", t0 + timedelta(days=2), t0 + timedelta(days=2, minutes=15)),
        TokenAnalyticsRow(ped_id, "Pediatría", date(2026, 11, 13), "CANCELADA_POR_USUARIO", t0 + timedelta(days=3), None),
        TokenAnalyticsRow(ped_id, "Pediatría", date(2026, 11, 14), "EN_ESPERA", t0 + timedelta(days=4), None),
    ]

    resp = env["client"].get(
        "/api/v1/admin/reports/summary?start_date=2026-11-01&end_date=2026-12-01",
        headers=admin_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_issued_tokens"] == 5
    assert body["total_attended"] == 2
    assert body["total_absent"] == 1
    assert body["total_cancelled"] == 1
    assert body["attendance_rate_percentage"] == 40.0
    assert body["avg_wait_time_minutes"] == 15.0
    assert body["avg_historical_wait_time_minutes"] == 15.0
    assert env["model_path"].is_file()
    forecast = body["ai_forecast"]
    assert forecast["model_loaded_from"] == env["model_path"].as_posix()
    assert len(forecast["predicted_wait_times_by_position"]) == 5
    assert isinstance(forecast["predicted_bottleneck_hours"], list)
    assert forecast["model_metrics"]["mae_minutes"] is not None
    assert body["ml_predicted_wait_time_minutes"] >= 0.0
    assert len(body["metrics_by_specialty"]) == 1


def test_bdd3_export_excel_binary_and_bdd4_bdd5_validations_and_rbac(env):
    admin_headers = _seed_user(env["user_repo"], env["jwt"], "admin", "admin@hospital.com")
    patient_headers = _seed_user(env["user_repo"], env["jwt"], "patient", "pat@test.com")
    doctor_headers = _seed_user(env["user_repo"], env["jwt"], "doctor", "doc@hospital.com")

    ped_id = str(uuid.uuid4())
    t0 = datetime(2026, 11, 15, 9, 0, tzinfo=timezone.utc)
    env["analytics_repo"].rows = [
        TokenAnalyticsRow(ped_id, "Pediatría", date(2026, 11, 15), "ATENDIDO", t0, t0 + timedelta(minutes=14)),
    ]

    # RBAC 403 for non-admins
    for hdrs in (patient_headers, doctor_headers):
        assert env["client"].get(
            "/api/v1/admin/reports/summary?start_date=2026-11-01&end_date=2026-12-01",
            headers=hdrs,
        ).status_code == 403
        assert env["client"].get(
            "/api/v1/admin/reports/export?start_date=2026-11-01&end_date=2026-12-01",
            headers=hdrs,
        ).status_code == 403

    # Invalid date range -> 422
    bad_dates = env["client"].get(
        "/api/v1/admin/reports/summary?start_date=2026-12-05&end_date=2026-11-01",
        headers=admin_headers,
    )
    assert bad_dates.status_code == 422
    assert "no puede ser posterior" in bad_dates.json()["detail"]

    # Valid XLSX binary export
    exp_resp = env["client"].get(
        "/api/v1/admin/reports/export?start_date=2026-11-01&end_date=2026-12-01&format=xlsx",
        headers=admin_headers,
    )
    assert exp_resp.status_code == 200
    assert (
        exp_resp.headers["content-type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert exp_resp.headers["content-disposition"] == (
        "attachment; filename=report_2026-11-01_2026-12-01.xlsx"
    )

    wb = load_workbook(io.BytesIO(exp_resp.content))
    ws = wb["Reporte Gerencial"]
    assert ws["A1"].value.startswith("MiFicha Hospital")


def test_retraining_replaces_model_and_rejects_non_admins(env):
    admin = _seed_user(env["user_repo"], env["jwt"], "admin", "admin@hospital.com")
    patient = _seed_user(env["user_repo"], env["jwt"], "patient", "pat@test.com")
    endpoint = "/api/v1/admin/reports/retrain-model"
    denied = env["client"].post(endpoint, headers=patient)
    assert denied.status_code == 403
    assert denied.json()["detail"] == "No tiene privilegios de Administrador para acceder a reportes"
    assert env["client"].post(endpoint, headers=admin).status_code == 422

    created = datetime(2026, 10, 1, 13, tzinfo=timezone.utc)
    for wait in (10, 20):
        env["analytics_repo"].rows.append(
            TokenAnalyticsRow(
                "service", "Pediatria", created.date(), "ATENDIDO",
                created, created + timedelta(minutes=wait),
            )
        )
        response = env["client"].post(endpoint, headers=admin)
        assert response.status_code == 200
        assert response.json()["training_samples"] == len(env["analytics_repo"].rows)
        assert response.json()["model_path"] == env["model_path"].as_posix()
        artifact_bytes = env["model_path"].read_bytes()
        if wait == 10:
            original = artifact_bytes
        else:
            assert artifact_bytes != original


def test_sql_repository_filters_by_issue_date_and_includes_all_statuses():
    engine = create_engine("sqlite://")
    ServicioMedicoDB.__table__.create(engine)
    FichaMedicaDB.__table__.create(engine)
    issued = datetime(2026, 11, 1, 23, 59, tzinfo=timezone.utc)
    service = ServicioMedicoDB(nombre="Pediatria", descripcion="Consulta", requisitos="Ninguno")
    other = ServicioMedicoDB(nombre="Cardiologia", descripcion="Consulta", requisitos="Ninguno")
    doctor_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    with Session(engine) as session:
        session.add_all([service, other])
        session.add_all([
            FichaMedicaDB(
                service_id=service_id, paciente_id=patient_id, doctor_id=doctor_id,
                target_date=date(2026, 11, 5), token_number=number, estado=state,
                created_at=created, estimated_time=issued, called_at=called,
            )
            for service_id, number, state, created, called in [
                (service.id, 1, "ATENDIDO", issued, issued + timedelta(minutes=12)),
                (service.id, 2, "ATENDIENDO", issued, issued + timedelta(minutes=18)),
                (service.id, 3, "EN_ESPERA", issued, None),
                (service.id, 4, "CANCELADA_POR_USUARIO", issued, None),
                (service.id, 5, "NO_ATENDIDO", issued + timedelta(minutes=1), None),
                (other.id, 1, "EN_ESPERA", issued, None),
            ]
        ])
        session.commit()
        repo = SqlAlchemyAnalyticsRepository(session)
        rows = repo.fetch_tokens_in_range(issued.date(), issued.date(), service.id)
        assert {row.queue_position for row in rows} == {1, 2, 3, 4}
        assert sorted(row.wait_time_minutes for row in rows if row.called_at) == [12.0, 18.0]
        assert len(repo.fetch_training_history()) == 6
        scheduled = repo.fetch_tokens_in_range(date(2026, 11, 5), date(2026, 11, 5), service.id, "target_date")
        assert {row.queue_position for row in scheduled} == {1, 2, 3, 4, 5}


def test_report_date_basis_aligns_totals_and_specialties(env):
    admin = _seed_user(env["user_repo"], env["jwt"], "admin", "admin@example.com")
    issued = datetime(2026, 11, 1, 16, tzinfo=timezone.utc)
    scheduled = date(2026, 11, 2)
    service_id = str(uuid.uuid4())
    env["analytics_repo"].rows = [
        TokenAnalyticsRow(service_id, "Pediatria", scheduled, status, issued, None)
        for status in ["ATENDIDO"] * 8 + ["NO_ATENDIDO", "EN_ESPERA"]
    ]
    query = "/api/v1/admin/reports/summary?start_date=2026-11-02&end_date=2026-11-02"
    client = env["client"]
    assert client.get(query, headers=admin).json()["total_issued_tokens"] == 0
    response = client.get(query + "&date_basis=target_date", headers=admin)
    assert response.status_code == 200
    result = response.json()
    assert result["period"]["date_basis"] == "target_date"
    assert result["total_issued_tokens"] == result["metrics_by_specialty"][0]["total_tokens"] == 10
    assert result["total_attended"] == 8
    assert result["absenteeism_rate_percentage"] == 10
    assert client.get(query + "&date_basis=invalid", headers=admin).status_code == 422

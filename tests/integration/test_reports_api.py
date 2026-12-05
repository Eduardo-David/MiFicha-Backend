"""API integration tests for Management Reports & Excel Export (CU-12 / B-011)."""

from __future__ import annotations

import io
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from src.features.reports.domain.models import TokenAnalyticsRow
from src.features.reports.domain.ports import IAnalyticsRepository
from src.features.reports.presentation.routes import get_analytics_repository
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
    ) -> List[TokenAnalyticsRow]:
        return [
            r
            for r in self.rows
            if start_date <= r.target_date <= end_date
            and (service_id is None or r.service_id == service_id)
        ]


@pytest.fixture()
def env():
    user_repo = _UserRepo()
    analytics_repo = _AnalyticsRepo()
    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_analytics_repository] = lambda: analytics_repo

    yield {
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
    assert "management_report_2026-11-01_2026-12-01.xlsx" in exp_resp.headers["content-disposition"]

    wb = load_workbook(io.BytesIO(exp_resp.content))
    ws = wb["Reporte Gerencial"]
    assert ws["A1"].value.startswith("MiFicha Hospital")

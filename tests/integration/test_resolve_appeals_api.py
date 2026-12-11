"""API integration tests for Admin Appeal Resolution & Sanction Clearing (CU-10 / B-009)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.models import (
    EstadoImpugnacion,
    ImpugnacionSancion,
    SancionPaciente,
)
from src.features.appointments.domain.ports import (
    IAppealRepository,
    IDeviceLookupPort,
    IPushNotificationService,
    ISanctionRepository,
)
from src.features.appointments.presentation.routes import (
    get_appeal_repository,
    get_appointment_uow,
    get_device_lookup,
    get_push_notification_service,
    get_sanction_repository,
)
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


class _SanctionRepo(ISanctionRepository):
    def __init__(self) -> None:
        self.sanctions: Dict[uuid.UUID, SancionPaciente] = {}

    def find_active_for_patient(self, paciente_id: uuid.UUID, current_time=None) -> Optional[SancionPaciente]:
        return next((s for s in self.sanctions.values() if s.paciente_id == paciente_id and s.esta_activa(current_time)), None)

    def find_by_id(self, sanction_id: uuid.UUID) -> Optional[SancionPaciente]:
        return self.sanctions.get(sanction_id)

    def find_by_appointment_id(self, appointment_id: uuid.UUID) -> Optional[SancionPaciente]:
        return None

    def save(self, sanction: SancionPaciente) -> None:
        self.sanctions[sanction.id] = sanction


class _AppealRepo(IAppealRepository):
    def __init__(self) -> None:
        self.appeals: Dict[uuid.UUID, ImpugnacionSancion] = {}

    def save(self, appeal: ImpugnacionSancion) -> None:
        self.appeals[appeal.id] = appeal

    def find_by_id(self, appeal_id: uuid.UUID) -> Optional[ImpugnacionSancion]:
        return self.appeals.get(appeal_id)

    def find_pending_by_sanction(self, sancion_id: uuid.UUID) -> Optional[ImpugnacionSancion]:
        return next((a for a in self.appeals.values() if a.sancion_id == sancion_id and a.estado == EstadoImpugnacion.PENDIENTE_DE_REVISION), None)

    def list_history(self, estado: Optional[EstadoImpugnacion]) -> List[ImpugnacionSancion]:
        return [a for a in self.appeals.values() if estado is None or a.estado == estado]

    def list_pending(self) -> List[ImpugnacionSancion]:
        return [a for a in self.appeals.values() if a.estado == EstadoImpugnacion.PENDIENTE_DE_REVISION]


class _UoW(IAppointmentUnitOfWork):
    def __enter__(self) -> _UoW:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


class _SpyPush(IPushNotificationService):
    def __init__(self) -> None:
        self.sent: List[dict] = []

    async def send_proximity_alert(self, device_token: str, token_number: int, tokens_remaining: int) -> bool:
        return True

    async def send_push_notification(self, device_token: str, title: str, body: str, sound: str = "alert_sound.mp3") -> bool:
        self.sent.append({"device_token": device_token, "title": title, "body": body})
        return True


class _DeviceLookup(IDeviceLookupPort):
    def get_device_token(self, paciente_id: uuid.UUID) -> Optional[str]:
        return f"android-{paciente_id}"


@pytest.fixture()
def env():
    user_repo = _UserRepo()
    sanction_repo = _SanctionRepo()
    appeal_repo = _AppealRepo()
    uow = _UoW()
    push = _SpyPush()
    lookup = _DeviceLookup()

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_sanction_repository] = lambda: sanction_repo
    app.dependency_overrides[get_appeal_repository] = lambda: appeal_repo
    app.dependency_overrides[get_appointment_uow] = lambda: uow
    app.dependency_overrides[get_push_notification_service] = lambda: push
    app.dependency_overrides[get_device_lookup] = lambda: lookup

    yield {
        "client": TestClient(app),
        "jwt": PyJWTTokenService(),
        "user_repo": user_repo,
        "sanction_repo": sanction_repo,
        "appeal_repo": appeal_repo,
        "push": push,
    }
    app.dependency_overrides.clear()


def _seed_user(repo: _UserRepo, jwt: PyJWTTokenService, role: str, email: str) -> tuple[User, dict]:
    user = User(id=uuid.uuid4(), email=email, password_hash="x", role=role, is_active=True)
    repo.save(user)
    tok = jwt.create_access_token({"sub": str(user.id), "email": email, "role": role})
    return user, {"Authorization": f"Bearer {tok}"}


def _seed_pending_appeal(env, patient_id: uuid.UUID) -> tuple[SancionPaciente, ImpugnacionSancion]:
    now = datetime.now(timezone.utc)
    sanction = SancionPaciente(
        paciente_id=patient_id,
        appointment_id=uuid.uuid4(),
        start_time=now - timedelta(hours=1),
        expires_at=now + timedelta(hours=47),
    )
    env["sanction_repo"].save(sanction)
    appeal = ImpugnacionSancion.crear(
        sancion_id=sanction.id,
        paciente_id=patient_id,
        motivo="Medical emergency proof uploaded",
        evidencia_url="/media/appeals/proof.jpg",
    )
    env["appeal_repo"].save(appeal)
    return sanction, appeal


def test_bdd1_and_bdd4_admin_approves_appeal_clears_sanction_and_guards_double_resolve(env):
    _, admin_headers = _seed_user(env["user_repo"], env["jwt"], "admin", "admin@hospital.com")
    patient, pat_headers = _seed_user(env["user_repo"], env["jwt"], "patient", "pat@test.com")
    sanction, appeal = _seed_pending_appeal(env, patient.id)

    list_resp = env["client"].get("/api/v1/admin/appeals/pending", headers=admin_headers)
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 1

    approve_resp = env["client"].post(
        f"/api/v1/admin/appeals/{appeal.id}/resolve",
        json={"decision": "APPROVED", "rejection_reason": None},
        headers=admin_headers,
    )
    assert approve_resp.status_code == 200
    assert approve_resp.json()["sanction_cleared"] is True
    assert env["sanction_repo"].find_by_id(sanction.id).is_active is False
    assert "reactivada exitosamente" in env["push"].sent[0]["body"]

    # Patient my-status reflects cleared sanction immediately
    status_resp = env["client"].get("/api/v1/appointments/sanctions/my-status", headers=pat_headers)
    assert status_resp.status_code == 200
    assert status_resp.json()["has_active_sanction"] is False

    # Double resolution -> 409
    again_resp = env["client"].post(
        f"/api/v1/admin/appeals/{appeal.id}/resolve",
        json={"decision": "APPROVED", "rejection_reason": None},
        headers=admin_headers,
    )
    assert again_resp.status_code == 409


def test_bdd2_bdd3_bdd5_reject_appeal_validation_and_rbac(env):
    _, admin_headers = _seed_user(env["user_repo"], env["jwt"], "admin", "admin@hospital.com")
    patient, pat_headers = _seed_user(env["user_repo"], env["jwt"], "patient", "pat@test.com")
    sanction, appeal = _seed_pending_appeal(env, patient.id)

    # Patient forbidden on admin endpoints -> 403
    assert env["client"].get("/api/v1/admin/appeals/pending", headers=pat_headers).status_code == 403
    assert env["client"].post(
        f"/api/v1/admin/appeals/{appeal.id}/resolve",
        json={"decision": "APPROVED"},
        headers=pat_headers,
    ).status_code == 403

    # Reject without explicit reason -> 400
    bad_reject = env["client"].post(
        f"/api/v1/admin/appeals/{appeal.id}/resolve",
        json={"decision": "REJECTED", "rejection_reason": None},
        headers=admin_headers,
    )
    assert bad_reject.status_code == 400

    # Reject with valid reason -> 200 and sanction stays active
    reason = "El certificado médico no coincide con la fecha de la cita"
    ok_reject = env["client"].post(
        f"/api/v1/admin/appeals/{appeal.id}/resolve",
        json={"decision": "REJECTED", "rejection_reason": reason},
        headers=admin_headers,
    )
    assert ok_reject.status_code == 200
    assert ok_reject.json()["sanction_cleared"] is False
    assert env["sanction_repo"].find_by_id(sanction.id).esta_activa() is True
    assert reason in env["push"].sent[0]["body"]


def test_admin_can_filter_appeal_history(env):
    _, admin = _seed_user(env["user_repo"], env["jwt"], "admin", "admin@example.com")
    patient, patient_headers = _seed_user(env["user_repo"], env["jwt"], "patient", "patient@example.com")
    _, pending = _seed_pending_appeal(env, patient.id)
    _, approved = _seed_pending_appeal(env, patient.id)
    _, rejected = _seed_pending_appeal(env, patient.id)
    client = env["client"]
    url = "/api/v1/admin/appeals"
    for appeal, body in (
        (approved, {"decision": "APPROVED"}),
        (rejected, {"decision": "REJECTED", "rejection_reason": "Evidencia insuficiente"}),
    ):
        assert client.post(f"{url}/{appeal.id}/resolve", json=body, headers=admin).status_code == 200

    for state, item in (("PENDIENTE", pending), ("APROBADA", approved), ("RECHAZADA", rejected)):
        response = client.get(url, params={"estado": state}, headers=admin)
        assert response.status_code == 200
        assert [row["appeal_id"] for row in response.json()] == [str(item.id)]
    rows = client.get(url, headers=admin).json()
    assert {row["estado"] for row in rows} == {"PENDIENTE_DE_REVISION", "APROBADA", "RECHAZADA"}
    rejected_row = next(row for row in rows if row["estado"] == "RECHAZADA")
    assert rejected_row["resolved_at"] is not None
    assert rejected_row["motivo_rechazo"] == "Evidencia insuficiente"
    assert client.get(url, params={"estado": "INVALIDO"}, headers=admin).status_code == 422
    assert client.get(url, headers=patient_headers).status_code == 403

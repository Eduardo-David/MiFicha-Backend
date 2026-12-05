"""API integration tests for Doctor Consultation Flow (CU-07 / B-006)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.events import InasistenciaRegistradaEvent
from src.features.appointments.domain.models import EstadoFicha, FichaMedica
from src.features.appointments.domain.ports import (
    IAbsenceEventPublisher,
    IQueueNotifier,
    ITokenRepository,
    QueueSnapshot,
)
from src.features.appointments.presentation.routes import (
    get_absence_event_publisher,
    get_alerts_handler,
    get_appointment_uow,
    get_queue_notifier,
    get_token_repository,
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


class _TokenRepo(ITokenRepository):
    def __init__(self) -> None:
        self.tokens: Dict[uuid.UUID, FichaMedica] = {}

    def save(self, token: FichaMedica) -> None:
        self.tokens[token.id] = token

    def find_by_id(self, token_id: uuid.UUID) -> Optional[FichaMedica]:
        return self.tokens.get(token_id)

    def find_active_by_patient_and_service(self, paciente_id: uuid.UUID, service_id: str) -> Optional[FichaMedica]:
        return None

    def acquire_next_token_number(self, service_id: str, doctor_id: uuid.UUID, target_date: date, max_quota: int) -> int:
        return 1

    def count_tokens_ahead(self, token: FichaMedica) -> int:
        return 0

    def get_queue_snapshot(self, service_id: str, target_date: date) -> QueueSnapshot:
        serving = max((t.token_number for t in self.tokens.values() if t.estado == EstadoFicha.ATENDIENDO), default=0)
        return QueueSnapshot(service_id=service_id, current_serving_number=serving, total_tokens_issued=len(self.tokens), tokens_in_line=0)

    def find_pending_alert_tokens(self, service_id: str, target_date: date) -> List[FichaMedica]:
        return []


class _UoW(IAppointmentUnitOfWork):
    def __enter__(self) -> _UoW:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


class _SpyNotifier(IQueueNotifier):
    def __init__(self) -> None:
        self.events: List[dict] = []

    def notify_queue_updated(self, service_id: str, current_serving_number: int, total_tokens_issued: int) -> None:
        self.events.append({"service_id": service_id, "serving": current_serving_number})


class _SpyAbsencePublisher(IAbsenceEventPublisher):
    def __init__(self) -> None:
        self.events: List[InasistenciaRegistradaEvent] = []

    async def publish_absence(self, event: InasistenciaRegistradaEvent) -> None:
        self.events.append(event)


@pytest.fixture()
def env():
    user_repo = _UserRepo()
    token_repo = _TokenRepo()
    uow = _UoW()
    notifier = _SpyNotifier()
    publisher = _SpyAbsencePublisher()

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_token_repository] = lambda: token_repo
    app.dependency_overrides[get_appointment_uow] = lambda: uow
    app.dependency_overrides[get_queue_notifier] = lambda: notifier
    app.dependency_overrides[get_absence_event_publisher] = lambda: publisher
    app.dependency_overrides[get_alerts_handler] = lambda: None

    yield {
        "client": TestClient(app),
        "jwt": PyJWTTokenService(),
        "user_repo": user_repo,
        "token_repo": token_repo,
        "notifier": notifier,
        "publisher": publisher,
    }
    app.dependency_overrides.clear()


def _seed_user(repo: _UserRepo, jwt: PyJWTTokenService, role: str, email: str) -> tuple[User, dict]:
    user = User(id=uuid.uuid4(), email=email, password_hash="x", role=role, is_active=True)
    repo.save(user)
    tok = jwt.create_access_token({"sub": str(user.id), "email": email, "role": role})
    return user, {"Authorization": f"Bearer {tok}"}


def test_bdd1_and_bdd2_call_and_complete_consultation(env):
    doc, doc_headers = _seed_user(env["user_repo"], env["jwt"], "doctor", "doc@hospital.com")
    tok = FichaMedica(
        paciente_id=uuid.uuid4(),
        service_id=str(uuid.uuid4()),
        doctor_id=doc.id,
        target_date=date(2026, 6, 15),
        token_number=1,
        estimated_time=datetime.now(timezone.utc),
    )
    env["token_repo"].save(tok)

    # Cannot skip EN_ESPERA -> ATENDIDO directly (409)
    skip_resp = env["client"].post(f"/api/v1/appointments/tokens/{tok.id}/complete", headers=doc_headers)
    assert skip_resp.status_code == 409

    # Call patient -> ATENDIENDO
    call_resp = env["client"].post(f"/api/v1/appointments/tokens/{tok.id}/call", headers=doc_headers)
    assert call_resp.status_code == 200
    assert call_resp.json()["status"] == "ATENDIENDO"
    assert env["token_repo"].find_by_id(tok.id).tolerance_expires_at is not None

    # Complete consultation -> ATENDIDO
    comp_resp = env["client"].post(f"/api/v1/appointments/tokens/{tok.id}/complete", headers=doc_headers)
    assert comp_resp.status_code == 200
    assert comp_resp.json()["status"] == "ATENDIDO"
    assert len(env["notifier"].events) == 2


def test_bdd3_and_bdd4_tolerance_gate_absent_and_security(env):
    doc, doc_headers = _seed_user(env["user_repo"], env["jwt"], "doctor", "doc@hospital.com")
    other_doc, other_headers = _seed_user(env["user_repo"], env["jwt"], "doctor", "other@hospital.com")
    patient, patient_headers = _seed_user(env["user_repo"], env["jwt"], "patient", "pat@test.com")
    now = datetime.now(timezone.utc)

    # Token called 5 minutes ago -> tolerance not expired -> 400
    tok_recent = FichaMedica(
        paciente_id=patient.id,
        service_id=str(uuid.uuid4()),
        doctor_id=doc.id,
        target_date=date(2026, 6, 15),
        token_number=1,
        estimated_time=now,
        estado=EstadoFicha.ATENDIENDO,
        called_at=now - timedelta(minutes=5),
        tolerance_expires_at=now + timedelta(minutes=5),
    )
    env["token_repo"].save(tok_recent)

    # Security checks
    assert env["client"].post(f"/api/v1/appointments/tokens/{tok_recent.id}/absent", headers=patient_headers).status_code == 403
    assert env["client"].post(f"/api/v1/appointments/tokens/{tok_recent.id}/absent", headers=other_headers).status_code == 403

    early_resp = env["client"].post(f"/api/v1/appointments/tokens/{tok_recent.id}/absent", headers=doc_headers)
    assert early_resp.status_code == 400
    assert "10 minutos de tolerancia" in early_resp.json()["detail"]

    # Token called 11 minutes ago -> NO_ATENDIDO + InasistenciaRegistradaEvent emitted
    tok_expired = FichaMedica(
        paciente_id=patient.id,
        service_id=str(uuid.uuid4()),
        doctor_id=doc.id,
        target_date=date(2026, 6, 15),
        token_number=2,
        estimated_time=now,
        estado=EstadoFicha.ATENDIENDO,
        called_at=now - timedelta(minutes=11),
        tolerance_expires_at=now - timedelta(minutes=1),
    )
    env["token_repo"].save(tok_expired)

    abs_resp = env["client"].post(f"/api/v1/appointments/tokens/{tok_expired.id}/absent", headers=doc_headers)
    assert abs_resp.status_code == 200
    assert abs_resp.json()["status"] == "NO_ATENDIDO"
    assert abs_resp.json()["event_emitted"] == "InasistenciaRegistradaEvent"
    assert len(env["publisher"].events) == 1
    assert env["publisher"].events[0].appointment_id == tok_expired.id

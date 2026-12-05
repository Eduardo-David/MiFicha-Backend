"""API integration tests for Voluntary Token Cancellation (CU-04 / B-003)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timezone
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from src.features.appointments.application.handlers.check_alerts_handler import (
    CheckProximityAlertsHandler,
)
from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.models import EstadoFicha, FichaMedica
from src.features.appointments.domain.ports import (
    IDeviceLookupPort,
    IPushNotificationService,
    IQueueNotifier,
    ITokenRepository,
    QueueSnapshot,
)
from src.features.appointments.presentation.routes import (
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


class _InMemUserRepo(IUserRepository):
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


class _InMemTokenRepo(ITokenRepository):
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
        return sum(
            1
            for item in self.tokens.values()
            if item.service_id == token.service_id
            and item.target_date == token.target_date
            and item.estado == EstadoFicha.EN_ESPERA
            and item.token_number < token.token_number
        )

    def get_queue_snapshot(self, service_id: str, target_date: date) -> QueueSnapshot:
        queue_tokens = [
            item for item in self.tokens.values() if item.service_id == service_id and item.target_date == target_date
        ]
        waiting = [item for item in queue_tokens if item.estado == EstadoFicha.EN_ESPERA]
        current = min((item.token_number for item in waiting), default=0)
        return QueueSnapshot(
            service_id=service_id,
            current_serving_number=current,
            total_tokens_issued=len(queue_tokens),
            tokens_in_line=len(waiting),
        )

    def find_pending_alert_tokens(self, service_id: str, target_date: date) -> List[FichaMedica]:
        return [
            item
            for item in self.tokens.values()
            if item.service_id == service_id
            and item.target_date == target_date
            and item.estado == EstadoFicha.EN_ESPERA
            and item.umbral_alerta is not None
            and not item.alerta_enviada
        ]


class _MemUoW(IAppointmentUnitOfWork):
    def __enter__(self) -> _MemUoW:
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
        self.events.append(
            {
                "service_id": service_id,
                "current_serving_number": current_serving_number,
                "total_tokens_issued": total_tokens_issued,
            }
        )


class _SpyPush(IPushNotificationService):
    def __init__(self) -> None:
        self.sent: List[dict] = []

    async def send_proximity_alert(self, device_token: str, token_number: int, tokens_remaining: int) -> bool:
        self.sent.append({"device_token": device_token, "token_number": token_number, "tokens_remaining": tokens_remaining})
        return True

    async def send_push_notification(self, device_token: str, title: str, body: str, sound: str = "alert_sound.mp3") -> bool:
        return True


class _DeviceLookup(IDeviceLookupPort):
    def get_device_token(self, paciente_id: uuid.UUID) -> Optional[str]:
        return f"dev-{paciente_id}"


@pytest.fixture()
def env():
    user_repo = _InMemUserRepo()
    token_repo = _InMemTokenRepo()
    uow = _MemUoW()
    notifier = _SpyNotifier()
    push = _SpyPush()
    alerts_handler = CheckProximityAlertsHandler(
        uow=uow, token_repo=token_repo, push_service=push, device_lookup=_DeviceLookup()
    )

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_appointment_uow] = lambda: uow
    app.dependency_overrides[get_token_repository] = lambda: token_repo
    app.dependency_overrides[get_queue_notifier] = lambda: notifier
    app.dependency_overrides[get_alerts_handler] = lambda: alerts_handler

    yield {
        "client": TestClient(app),
        "jwt": PyJWTTokenService(),
        "user_repo": user_repo,
        "token_repo": token_repo,
        "notifier": notifier,
        "push": push,
    }
    app.dependency_overrides.clear()


def _seed_patient(user_repo: _InMemUserRepo, jwt: PyJWTTokenService, email: str) -> tuple[User, dict]:
    user = User(id=uuid.uuid4(), email=email, password_hash="x", role="patient", is_active=True)
    user_repo.save(user)
    token = jwt.create_access_token({"sub": str(user.id), "email": user.email, "role": user.role})
    return user, {"Authorization": f"Bearer {token}"}


def _seed_token(
    token_repo: _InMemTokenRepo,
    paciente_id: uuid.UUID,
    service_id: str,
    number: int,
    estado: EstadoFicha = EstadoFicha.EN_ESPERA,
) -> FichaMedica:
    tok = FichaMedica(
        paciente_id=paciente_id,
        service_id=service_id,
        doctor_id=uuid.uuid4(),
        target_date=date(2026, 6, 15),
        token_number=number,
        estimated_time=datetime.combine(date(2026, 6, 15), time(8, 0), tzinfo=timezone.utc),
        estado=estado,
    )
    token_repo.save(tok)
    return tok


def test_bdd1_cancel_token_with_sufficient_anticipation_and_trigger_alert(env):
    p1, _ = _seed_patient(env["user_repo"], env["jwt"], "p1@test.com")
    p2, _ = _seed_patient(env["user_repo"], env["jwt"], "p2@test.com")
    p3, headers_p3 = _seed_patient(env["user_repo"], env["jwt"], "p3@test.com")
    p4, _ = _seed_patient(env["user_repo"], env["jwt"], "p4@test.com")
    svc = str(uuid.uuid4())

    _seed_token(env["token_repo"], p1.id, svc, 1)
    _seed_token(env["token_repo"], p2.id, svc, 2)
    t3 = _seed_token(env["token_repo"], p3.id, svc, 3)  # 2 ahead
    t4 = _seed_token(env["token_repo"], p4.id, svc, 4)
    t4.umbral_alerta = 2  # triggers when t3 is cancelled

    resp = env["client"].post(f"/api/v1/appointments/tokens/{t3.id}/cancel", headers=headers_p3)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "CANCELADA_POR_USUARIO"
    assert env["token_repo"].find_by_id(t3.id).estado == EstadoFicha.CANCELADA_POR_USUARIO
    assert len(env["notifier"].events) == 1
    assert len(env["push"].sent) == 1
    assert env["push"].sent[0]["tokens_remaining"] == 2


def test_bdd2_extemporaneous_cancellation_returns_400(env):
    p1, _ = _seed_patient(env["user_repo"], env["jwt"], "p1@test.com")
    p2, headers_p2 = _seed_patient(env["user_repo"], env["jwt"], "p2@test.com")
    svc = str(uuid.uuid4())
    _seed_token(env["token_repo"], p1.id, svc, 1)
    t2 = _seed_token(env["token_repo"], p2.id, svc, 2)  # Only 1 patient ahead (< 2)

    resp = env["client"].post(f"/api/v1/appointments/tokens/{t2.id}/cancel", headers=headers_p2)
    assert resp.status_code == 400


def test_bdd3_cannot_cancel_another_patients_token_403(env):
    owner, _ = _seed_patient(env["user_repo"], env["jwt"], "owner@test.com")
    attacker, headers_attacker = _seed_patient(env["user_repo"], env["jwt"], "attacker@test.com")
    tok = _seed_token(env["token_repo"], owner.id, str(uuid.uuid4()), 5)

    resp = env["client"].post(f"/api/v1/appointments/tokens/{tok.id}/cancel", headers=headers_attacker)
    assert resp.status_code == 403


def test_bdd4_invalid_state_returns_409_and_not_found_returns_404(env):
    patient, headers = _seed_patient(env["user_repo"], env["jwt"], "p@test.com")
    attended = _seed_token(env["token_repo"], patient.id, str(uuid.uuid4()), 1, estado=EstadoFicha.ATENDIDO)

    resp_409 = env["client"].post(f"/api/v1/appointments/tokens/{attended.id}/cancel", headers=headers)
    assert resp_409.status_code == 409

    resp_404 = env["client"].post(f"/api/v1/appointments/tokens/{uuid.uuid4()}/cancel", headers=headers)
    assert resp_404.status_code == 404

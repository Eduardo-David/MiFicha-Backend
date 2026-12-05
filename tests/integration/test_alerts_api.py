"""API integration tests for Proximity Alerts (CU-05 / B-004)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timezone
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.models import EstadoFicha, FichaMedica
from src.features.appointments.domain.ports import (
    IDeviceLookupPort,
    IPushNotificationService,
    ITokenRepository,
    QueueSnapshot,
)
from src.features.appointments.presentation.routes import (
    get_appointment_uow,
    get_device_lookup,
    get_push_notification_service,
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
        return QueueSnapshot(service_id=service_id, current_serving_number=0, total_tokens_issued=0, tokens_in_line=0)

    def find_pending_alert_tokens(self, service_id: str, target_date: date) -> List[FichaMedica]:
        return []


class _MemUoW(IAppointmentUnitOfWork):
    def __enter__(self) -> _MemUoW:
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
        self.sent.append({"device_token": device_token, "token_number": token_number, "tokens_remaining": tokens_remaining})
        return True

    async def send_push_notification(self, device_token: str, title: str, body: str, sound: str = "alert_sound.mp3") -> bool:
        return True


class _DeviceLookup(IDeviceLookupPort):
    def get_device_token(self, paciente_id: uuid.UUID) -> Optional[str]:
        return f"android-{paciente_id}"


@pytest.fixture()
def env():
    user_repo = _InMemUserRepo()
    token_repo = _InMemTokenRepo()
    uow = _MemUoW()
    push = _SpyPush()
    lookup = _DeviceLookup()

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_appointment_uow] = lambda: uow
    app.dependency_overrides[get_token_repository] = lambda: token_repo
    app.dependency_overrides[get_push_notification_service] = lambda: push
    app.dependency_overrides[get_device_lookup] = lambda: lookup

    yield {
        "client": TestClient(app),
        "jwt": PyJWTTokenService(),
        "user_repo": user_repo,
        "token_repo": token_repo,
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


def test_bdd1_and_bdd3_configure_alert_and_immediate_dispatch(env):
    p1, _ = _seed_patient(env["user_repo"], env["jwt"], "p1@test.com")
    p2, _ = _seed_patient(env["user_repo"], env["jwt"], "p2@test.com")
    p3, _ = _seed_patient(env["user_repo"], env["jwt"], "p3@test.com")
    p5, headers_p5 = _seed_patient(env["user_repo"], env["jwt"], "p5@test.com")
    p8, headers_p8 = _seed_patient(env["user_repo"], env["jwt"], "p8@test.com")
    svc = str(uuid.uuid4())

    _seed_token(env["token_repo"], p1.id, svc, 1)
    _seed_token(env["token_repo"], p2.id, svc, 2)
    _seed_token(env["token_repo"], p3.id, svc, 3)
    t5 = _seed_token(env["token_repo"], p5.id, svc, 5)  # 3 ahead
    t8 = _seed_token(env["token_repo"], p8.id, svc, 8)  # 4 ahead

    resp_cfg = env["client"].put(
        f"/api/v1/appointments/tokens/{t8.id}/alert",
        json={"threshold_tokens": 3},
        headers=headers_p8,
    )
    assert resp_cfg.status_code == 200
    assert resp_cfg.json()["alert_status"] == "CONFIGURED"
    assert len(env["push"].sent) == 0

    resp_imm = env["client"].put(
        f"/api/v1/appointments/tokens/{t5.id}/alert",
        json={"threshold_tokens": 5},
        headers=headers_p5,
    )
    assert resp_imm.status_code == 200
    assert resp_imm.json()["alert_status"] == "DISPATCHED_IMMEDIATELY"
    assert len(env["push"].sent) == 1
    assert env["token_repo"].find_by_id(t5.id).alerta_enviada is True


def test_bdd4_invalid_threshold_returns_422_and_inactive_returns_400(env):
    p, headers = _seed_patient(env["user_repo"], env["jwt"], "p@test.com")
    other, other_headers = _seed_patient(env["user_repo"], env["jwt"], "other@test.com")
    svc = str(uuid.uuid4())
    active = _seed_token(env["token_repo"], p.id, svc, 4)
    attended = _seed_token(env["token_repo"], p.id, svc, 1, estado=EstadoFicha.ATENDIDO)

    resp_422 = env["client"].put(
        f"/api/v1/appointments/tokens/{active.id}/alert",
        json={"threshold_tokens": 4},
        headers=headers,
    )
    assert resp_422.status_code == 422

    resp_400 = env["client"].put(
        f"/api/v1/appointments/tokens/{attended.id}/alert",
        json={"threshold_tokens": 3},
        headers=headers,
    )
    assert resp_400.status_code == 400

    resp_403 = env["client"].put(
        f"/api/v1/appointments/tokens/{active.id}/alert",
        json={"threshold_tokens": 2},
        headers=other_headers,
    )
    assert resp_403.status_code == 403

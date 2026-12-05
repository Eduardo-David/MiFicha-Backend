"""API integration tests for Automatic Sanctions & Status Endpoint (CU-08 / B-007)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from src.features.appointments.application.ports import (
    DailyScheduleConfig,
    IAppointmentUnitOfWork,
    IScheduleQuotaProvider,
)
from src.features.appointments.domain.models import EstadoFicha, FichaMedica, SancionPaciente
from src.features.appointments.domain.ports import (
    IDeviceLookupPort,
    IPushNotificationService,
    IQueueNotifier,
    ISanctionRepository,
    ITokenRepository,
    QueueSnapshot,
)
from src.features.appointments.presentation.routes import (
    get_alerts_handler,
    get_appointment_uow,
    get_device_lookup,
    get_push_notification_service,
    get_queue_notifier,
    get_sanction_repository,
    get_schedule_quota_provider,
    get_token_repository,
)
from src.features.services.domain.models import ServicioMedico
from src.features.services.domain.ports import IServiceRepository
from src.features.services.presentation.routes import get_service_repository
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


class _ServiceRepo(IServiceRepository):
    def __init__(self) -> None:
        self.services: Dict[str, ServicioMedico] = {}

    def save(self, service: ServicioMedico) -> None:
        self.services[service.id] = service

    def find_by_id(self, service_id: str) -> Optional[ServicioMedico]:
        return self.services.get(service_id)

    def find_by_name_insensitive(self, nombre: str) -> Optional[ServicioMedico]:
        return None

    def list_all(self, active_only: bool = False) -> List[ServicioMedico]:
        return list(self.services.values())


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
        return QueueSnapshot(service_id=service_id, current_serving_number=0, total_tokens_issued=len(self.tokens), tokens_in_line=0)

    def find_pending_alert_tokens(self, service_id: str, target_date: date) -> List[FichaMedica]:
        return []


class _SanctionRepo(ISanctionRepository):
    def __init__(self) -> None:
        self.sanctions: Dict[uuid.UUID, SancionPaciente] = {}

    def find_active_for_patient(
        self,
        paciente_id: uuid.UUID,
        current_time: Optional[datetime] = None,
    ) -> Optional[SancionPaciente]:
        active = [
            s
            for s in self.sanctions.values()
            if s.paciente_id == paciente_id and s.esta_activa(current_time)
        ]
        if not active:
            return None
        return max(active, key=lambda s: s.expires_at)

    def find_by_id(self, sanction_id: uuid.UUID) -> Optional[SancionPaciente]:
        return self.sanctions.get(sanction_id)

    def find_by_appointment_id(self, appointment_id: uuid.UUID) -> Optional[SancionPaciente]:
        for s in self.sanctions.values():
            if s.appointment_id == appointment_id:
                return s
        return None

    def save(self, sanction: SancionPaciente) -> None:
        self.sanctions[sanction.id] = sanction


class _UoW(IAppointmentUnitOfWork):
    def __enter__(self) -> _UoW:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


class _NoOpNotifier(IQueueNotifier):
    def notify_queue_updated(self, service_id: str, current_serving_number: int, total_tokens_issued: int) -> None:
        pass


class _SpyPush(IPushNotificationService):
    def __init__(self) -> None:
        self.sent: List[dict] = []

    async def send_proximity_alert(self, device_token: str, token_number: int, tokens_remaining: int) -> bool:
        return True

    async def send_push_notification(self, device_token: str, title: str, body: str, sound: str = "alert_sound.mp3") -> bool:
        self.sent.append({"device_token": device_token, "title": title, "body": body, "sound": sound})
        return True


class _DeviceLookup(IDeviceLookupPort):
    def get_device_token(self, paciente_id: uuid.UUID) -> Optional[str]:
        return f"android-{paciente_id}"


class _FixedQuota(IScheduleQuotaProvider):
    def get_daily_config(self, service_id: str, doctor_id: uuid.UUID, target_date: date) -> DailyScheduleConfig:
        from datetime import time

        return DailyScheduleConfig(start_time=time(8, 0), max_tokens=16)


@pytest.fixture()
def env():
    user_repo = _UserRepo()
    service_repo = _ServiceRepo()
    token_repo = _TokenRepo()
    sanction_repo = _SanctionRepo()
    uow = _UoW()
    push = _SpyPush()
    lookup = _DeviceLookup()

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_service_repository] = lambda: service_repo
    app.dependency_overrides[get_token_repository] = lambda: token_repo
    app.dependency_overrides[get_sanction_repository] = lambda: sanction_repo
    app.dependency_overrides[get_appointment_uow] = lambda: uow
    app.dependency_overrides[get_queue_notifier] = lambda: _NoOpNotifier()
    app.dependency_overrides[get_push_notification_service] = lambda: push
    app.dependency_overrides[get_device_lookup] = lambda: lookup
    app.dependency_overrides[get_schedule_quota_provider] = lambda: _FixedQuota()
    app.dependency_overrides[get_alerts_handler] = lambda: None

    yield {
        "client": TestClient(app),
        "jwt": PyJWTTokenService(),
        "user_repo": user_repo,
        "service_repo": service_repo,
        "token_repo": token_repo,
        "sanction_repo": sanction_repo,
        "push": push,
    }
    app.dependency_overrides.clear()


def _seed_user(repo: _UserRepo, jwt: PyJWTTokenService, role: str, email: str) -> tuple[User, dict]:
    user = User(id=uuid.uuid4(), email=email, password_hash="x", role=role, is_active=True)
    repo.save(user)
    tok = jwt.create_access_token({"sub": str(user.id), "email": email, "role": role})
    return user, {"Authorization": f"Bearer {tok}"}


def test_absent_triggers_48h_sanction_status_and_blocks_b002_reservation(env):
    doc, doc_headers = _seed_user(env["user_repo"], env["jwt"], "doctor", "doc@hospital.com")
    patient, pat_headers = _seed_user(env["user_repo"], env["jwt"], "patient", "pat@mificha.com")
    svc = ServicioMedico(nombre="Cardiología", descripcion="Desc", requisitos="DNI")
    env["service_repo"].save(svc)

    # Clean patient checks my-status
    clean_resp = env["client"].get("/api/v1/appointments/sanctions/my-status", headers=pat_headers)
    assert clean_resp.status_code == 200
    assert clean_resp.json()["has_active_sanction"] is False
    assert clean_resp.json()["can_appeal"] is False

    # Doctor marks an expired ATENDIENDO token absent -> emits InasistenciaRegistradaEvent -> ApplySanctionHandler
    now = datetime.now(timezone.utc)
    tok = FichaMedica(
        paciente_id=patient.id,
        service_id=svc.id,
        doctor_id=doc.id,
        target_date=date(2026, 12, 10),
        token_number=1,
        estimated_time=now,
        estado=EstadoFicha.ATENDIENDO,
        called_at=now - timedelta(minutes=15),
        tolerance_expires_at=now - timedelta(minutes=5),
    )
    env["token_repo"].save(tok)

    abs_resp = env["client"].post(f"/api/v1/appointments/tokens/{tok.id}/absent", headers=doc_headers)
    assert abs_resp.status_code == 200
    assert len(env["push"].sent) == 1
    assert env["push"].sent[0]["title"] == "Cuenta Suspendida por Inasistencia"

    # Patient now sees active sanction in /sanctions/my-status
    status_resp = env["client"].get("/api/v1/appointments/sanctions/my-status", headers=pat_headers)
    assert status_resp.status_code == 200
    body = status_resp.json()
    assert body["has_active_sanction"] is True
    assert body["can_appeal"] is True
    assert 47.0 <= body["remaining_hours"] <= 48.1

    # Patient tries to book a new token via B-002 -> blocked with 403 Forbidden
    reserve_resp = env["client"].post(
        "/api/v1/appointments/tokens",
        json={"service_id": svc.id, "doctor_id": str(doc.id), "target_date": "2026-12-11"},
        headers=pat_headers,
    )
    assert reserve_resp.status_code == 403
    assert "suspensión activa" in reserve_resp.json()["detail"]


def test_my_status_requires_authentication(env):
    resp = env["client"].get("/api/v1/appointments/sanctions/my-status")
    assert resp.status_code == 401

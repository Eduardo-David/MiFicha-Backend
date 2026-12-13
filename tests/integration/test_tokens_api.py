"""Integration tests for Medical Token Reservation & Queue Status API (CU-03 / B-002)."""

from __future__ import annotations

import threading
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from src.features.appointments.application.ports import (
    DailyScheduleConfig,
    IAppointmentUnitOfWork,
    IScheduleQuotaProvider,
)
from src.features.appointments.domain.exceptions import CuposAgotadosError
from src.features.appointments.domain.models import (
    EstadoFicha,
    FichaMedica,
    SancionPaciente,
)
from src.features.appointments.domain.ports import (
    IQueueNotifier,
    ISanctionRepository,
    ITokenRepository,
    QueueSnapshot,
)
from src.features.appointments.presentation.routes import (
    get_appointment_uow,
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


class InMemoryUserRepository(IUserRepository):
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


class InMemoryServiceRepository(IServiceRepository):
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


class InMemoryTokenRepository(ITokenRepository):
    def __init__(self) -> None:
        self.tokens: Dict[uuid.UUID, FichaMedica] = {}
        self._counters: Dict[tuple, int] = {}
        self._lock = threading.Lock()

    def save(self, token: FichaMedica) -> None:
        self.tokens[token.id] = token

    def find_by_id(self, token_id: uuid.UUID) -> Optional[FichaMedica]:
        return self.tokens.get(token_id)

    def find_active_by_patient_and_service(
        self,
        paciente_id: uuid.UUID,
        service_id: str,
    ) -> Optional[FichaMedica]:
        for token in self.tokens.values():
            if (
                token.paciente_id == paciente_id
                and token.service_id == service_id
                and token.estado == EstadoFicha.EN_ESPERA
            ):
                return token
        return None

    def acquire_next_token_number(
        self,
        service_id: str,
        doctor_id: uuid.UUID,
        target_date: date,
        max_quota: int,
    ) -> int:
        key = (service_id, doctor_id, target_date)
        with self._lock:
            active_count = sum(
                1
                for t in self.tokens.values()
                if (t.service_id, t.doctor_id, t.target_date) == key
                and t.estado != EstadoFicha.CANCELADA_POR_USUARIO
            )
            if active_count >= max_quota:
                raise CuposAgotadosError()
            next_num = self._counters.get(key, 0) + 1
            self._counters[key] = next_num
            return next_num

    def count_tokens_ahead(self, token: FichaMedica) -> int:
        return sum(
            1
            for t in self.tokens.values()
            if t.service_id == token.service_id
            and t.target_date == token.target_date
            and t.estado == EstadoFicha.EN_ESPERA
            and t.token_number < token.token_number
        )

    def get_queue_snapshot(self, service_id: str, target_date: date) -> QueueSnapshot:
        matching = [
            t
            for t in self.tokens.values()
            if t.service_id == service_id and t.target_date == target_date
        ]
        serving = max(
            (t.token_number for t in matching if t.estado == EstadoFicha.ATENDIENDO),
            default=0,
        )
        total_issued = sum(
            1 for t in matching if t.estado != EstadoFicha.CANCELADA_POR_USUARIO
        )
        in_line = sum(1 for t in matching if t.estado == EstadoFicha.EN_ESPERA)
        return QueueSnapshot(
            service_id=service_id,
            current_serving_number=serving,
            total_tokens_issued=total_issued,
            tokens_in_line=in_line,
        )

    def find_pending_alert_tokens(
        self, service_id: str, target_date: date
    ) -> List[FichaMedica]:
        return []


class InMemorySanctionRepository(ISanctionRepository):
    def __init__(self) -> None:
        self.sanctions: Dict[uuid.UUID, SancionPaciente] = {}

    def find_active_for_patient(
        self,
        paciente_id: uuid.UUID,
        current_time: Optional[datetime] = None,
    ) -> Optional[SancionPaciente]:
        for sanction in self.sanctions.values():
            if sanction.paciente_id == paciente_id and sanction.esta_activa(current_time):
                return sanction
        return None

    def find_by_id(self, sanction_id: uuid.UUID) -> Optional[SancionPaciente]:
        return self.sanctions.get(sanction_id)

    def find_by_appointment_id(
        self,
        appointment_id: uuid.UUID,
    ) -> Optional[SancionPaciente]:
        for sanction in self.sanctions.values():
            if sanction.appointment_id == appointment_id:
                return sanction
        return None

    def save(self, sanction: SancionPaciente) -> None:
        self.sanctions[sanction.id] = sanction


class FakeAppointmentUnitOfWork(IAppointmentUnitOfWork):
    def __enter__(self) -> IAppointmentUnitOfWork:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


class RecordingQueueNotifier(IQueueNotifier):
    def __init__(self) -> None:
        self.events: List[dict] = []

    def notify_queue_updated(
        self,
        service_id: str,
        current_serving_number: int,
        total_tokens_issued: int,
    ) -> None:
        self.events.append(
            {
                "event": "QUEUE_UPDATED",
                "service_id": service_id,
                "current_serving_number": current_serving_number,
                "total_tokens_issued": total_tokens_issued,
            }
        )


class ConfigurableScheduleProvider(IScheduleQuotaProvider):
    def __init__(self, max_tokens: int = 16) -> None:
        self.max_tokens = max_tokens

    def get_daily_config(
        self,
        service_id: str,
        doctor_id: uuid.UUID,
        target_date: date,
    ) -> DailyScheduleConfig:
        return DailyScheduleConfig(start_time=time(8, 0), max_tokens=self.max_tokens)


@pytest.fixture
def tokens_setup():
    user_repo = InMemoryUserRepository()
    service_repo = InMemoryServiceRepository()
    token_repo = InMemoryTokenRepository()
    sanction_repo = InMemorySanctionRepository()
    notifier = RecordingQueueNotifier()
    schedule_provider = ConfigurableScheduleProvider(max_tokens=16)
    token_service = PyJWTTokenService()

    service_id = uuid.uuid4()
    service_repo.save(
        ServicioMedico(
            id=str(service_id),
            nombre="Pediatría",
            descripcion="Atención infantil",
            requisitos="Carnet",
            is_active=True,
        )
    )
    doctor = User(
        id=uuid.uuid4(),
        persona_id=None,
        email="doctor@mificha.com",
        password_hash="h",
        role="doctor",
        especialidad_id=str(service_id),
    )
    patient1 = User(
        id=uuid.uuid4(),
        persona_id=uuid.uuid4(),
        email="p1@mificha.com",
        password_hash="h",
        role="patient",
    )
    patient2 = User(
        id=uuid.uuid4(),
        persona_id=uuid.uuid4(),
        email="p2@mificha.com",
        password_hash="h",
        role="patient",
    )
    for user in (doctor, patient1, patient2):
        user_repo.save(user)

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_service_repository] = lambda: service_repo
    app.dependency_overrides[get_token_repository] = lambda: token_repo
    app.dependency_overrides[get_sanction_repository] = lambda: sanction_repo
    app.dependency_overrides[get_appointment_uow] = FakeAppointmentUnitOfWork
    app.dependency_overrides[get_queue_notifier] = lambda: notifier
    app.dependency_overrides[get_schedule_quota_provider] = lambda: schedule_provider

    with TestClient(app) as client:
        yield {
            "client": client,
            "service_id": service_id,
            "doctor_id": doctor.id,
            "patient1": patient1,
            "patient2": patient2,
            "tokens": {
                "p1": token_service.create_access_token({"sub": str(patient1.id)}),
                "p2": token_service.create_access_token({"sub": str(patient2.id)}),
            },
            "sanction_repo": sanction_repo,
            "notifier": notifier,
            "schedule_provider": schedule_provider,
        }

    app.dependency_overrides.clear()


def test_reserve_token_happy_path_and_queue_status(tokens_setup) -> None:
    """BDD Scenario 1: Authenticated patient reserves sequential token and emits event."""
    client = tokens_setup["client"]
    p1_token = tokens_setup["tokens"]["p1"]
    service_id = tokens_setup["service_id"]
    doctor_id = tokens_setup["doctor_id"]
    notifier = tokens_setup["notifier"]

    resp = client.post(
        "/api/v1/appointments/tokens",
        headers={"Authorization": f"Bearer {p1_token}"},
        json={
            "service_id": str(service_id),
            "doctor_id": str(doctor_id),
            "target_date": "2026-12-05",
        },
    )

    assert resp.status_code == 201
    data = resp.json()
    assert data["token_number"] == 1
    assert data["status"] == "EN_ESPERA"
    assert data["service_name"] == "Pediatría"
    assert data["tokens_ahead"] == 0
    assert len(notifier.events) == 1
    assert notifier.events[0]["event"] == "QUEUE_UPDATED"

    queue_resp = client.get(
        f"/api/v1/appointments/queue-status?service_id={service_id}&target_date=2026-12-05",
        headers={"Authorization": f"Bearer {p1_token}"},
    )
    assert queue_resp.status_code == 200
    assert queue_resp.json()["total_tokens_issued"] == 1
    assert queue_resp.json()["tokens_in_line"] == 1
    assert queue_resp.json()["estimated_wait_minutes"] == 15


def test_reserve_token_rejected_when_patient_sanctioned(tokens_setup) -> None:
    """BDD Scenario 2: Active 48-hour sanction returns 403 Forbidden (RN-04 / E1)."""
    client = tokens_setup["client"]
    p1 = tokens_setup["patient1"]
    p1_token = tokens_setup["tokens"]["p1"]
    sanction_repo = tokens_setup["sanction_repo"]

    now = datetime.now(timezone.utc)
    sanction_repo.save(
        SancionPaciente(
            paciente_id=p1.id,
            start_time=now,
            expires_at=now + timedelta(hours=48),
        )
    )

    resp = client.post(
        "/api/v1/appointments/tokens",
        headers={"Authorization": f"Bearer {p1_token}"},
        json={
            "service_id": str(tokens_setup["service_id"]),
            "doctor_id": str(tokens_setup["doctor_id"]),
            "target_date": "2026-12-05",
        },
    )

    assert resp.status_code == 403
    assert "suspensión activa" in resp.json()["detail"]


def test_reserve_token_rejects_duplicate_active_specialty(tokens_setup) -> None:
    """BDD Scenario 3: Duplicate active token in same specialty returns 409 (RN-03 / E2)."""
    client = tokens_setup["client"]
    p1_token = tokens_setup["tokens"]["p1"]
    payload = {
        "service_id": str(tokens_setup["service_id"]),
        "doctor_id": str(tokens_setup["doctor_id"]),
        "target_date": "2026-12-05",
    }

    assert (
        client.post(
            "/api/v1/appointments/tokens",
            headers={"Authorization": f"Bearer {p1_token}"},
            json=payload,
        ).status_code
        == 201
    )

    dup_resp = client.post(
        "/api/v1/appointments/tokens",
        headers={"Authorization": f"Bearer {p1_token}"},
        json=payload,
    )
    assert dup_resp.status_code == 409
    assert "turno pendiente (número de ficha 1) en esta especialidad" in dup_resp.json()["detail"]


def test_reserve_token_rejects_when_daily_quota_full(tokens_setup) -> None:
    """BDD Scenario 4: Full daily quota returns 400 Bad Request (Exception E3)."""
    client = tokens_setup["client"]
    tokens_setup["schedule_provider"].max_tokens = 1
    payload = {
        "service_id": str(tokens_setup["service_id"]),
        "doctor_id": str(tokens_setup["doctor_id"]),
        "target_date": "2026-12-05",
    }

    assert (
        client.post(
            "/api/v1/appointments/tokens",
            headers={"Authorization": f"Bearer {tokens_setup['tokens']['p1']}"},
            json=payload,
        ).status_code
        == 201
    )

    full_resp = client.post(
        "/api/v1/appointments/tokens",
        headers={"Authorization": f"Bearer {tokens_setup['tokens']['p2']}"},
        json=payload,
    )
    assert full_resp.status_code == 400
    assert full_resp.json() == {"detail": "Cupos agotados para la fecha seleccionada"}

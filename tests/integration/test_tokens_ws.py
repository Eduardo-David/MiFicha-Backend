"""Integration tests for WebSocket real-time virtual queue broadcasts (CU-03 / B-002)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from typing import Dict, List, Optional

from fastapi.testclient import TestClient

from src.features.appointments.application.ports import (
    DailyScheduleConfig,
    IAppointmentUnitOfWork,
    IScheduleQuotaProvider,
)
from src.features.appointments.data.websocket_notifier import WebSocketQueueNotifier
from src.features.appointments.domain.models import FichaMedica, SancionPaciente
from src.features.appointments.domain.ports import (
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
        self.counter = 0

    def save(self, token: FichaMedica) -> None:
        self.tokens[token.id] = token

    def find_by_id(self, token_id: uuid.UUID) -> Optional[FichaMedica]:
        return self.tokens.get(token_id)

    def find_active_by_patient_and_service(
        self, paciente_id: uuid.UUID, service_id: str
    ) -> Optional[FichaMedica]:
        return None

    def acquire_next_token_number(
        self, service_id: str, doctor_id: uuid.UUID, target_date: date, max_quota: int
    ) -> int:
        self.counter += 1
        return self.counter

    def count_tokens_ahead(self, token: FichaMedica) -> int:
        return len(self.tokens) - 1

    def get_queue_snapshot(self, service_id: str, target_date: date) -> QueueSnapshot:
        return QueueSnapshot(
            service_id=service_id,
            current_serving_number=0,
            total_tokens_issued=len(self.tokens),
            tokens_in_line=len(self.tokens),
        )

    def find_pending_alert_tokens(
        self, service_id: str, target_date: date
    ) -> List[FichaMedica]:
        return []


class _SanctionRepo(ISanctionRepository):
    def find_active_for_patient(
        self, paciente_id: uuid.UUID, current_time: Optional[datetime] = None
    ) -> Optional[SancionPaciente]:
        return None

    def find_by_id(self, sanction_id: uuid.UUID) -> Optional[SancionPaciente]:
        return None

    def find_by_appointment_id(
        self, appointment_id: uuid.UUID
    ) -> Optional[SancionPaciente]:
        return None

    def save(self, sanction: SancionPaciente) -> None:
        pass


class _UoW(IAppointmentUnitOfWork):
    def __enter__(self) -> IAppointmentUnitOfWork:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


class _ScheduleProvider(IScheduleQuotaProvider):
    def get_daily_config(
        self, service_id: str, doctor_id: uuid.UUID, target_date: date
    ) -> DailyScheduleConfig:
        return DailyScheduleConfig(start_time=time(8, 0), max_tokens=16)


def test_websocket_receives_queue_updated_event_on_token_reservation() -> None:
    """BDD Scenario 1: Reserving a token broadcasts QUEUE_UPDATED over WebSocket."""
    user_repo = _UserRepo()
    service_repo = _ServiceRepo()
    token_repo = _TokenRepo()
    ws_notifier = WebSocketQueueNotifier()

    service_id = uuid.uuid4()
    service_repo.save(
        ServicioMedico(
            id=str(service_id),
            nombre="Pediatría",
            descripcion="Atención infantil",
            requisitos="Carnet",
        )
    )
    doctor = User(
        id=uuid.uuid4(),
        persona_id=None,
        email="ws-doc@mificha.com",
        password_hash="h",
        role="doctor",
        especialidad_id=str(service_id),
    )
    patient = User(
        id=uuid.uuid4(),
        persona_id=uuid.uuid4(),
        email="ws-patient@mificha.com",
        password_hash="h",
        role="patient",
    )
    user_repo.save(doctor)
    user_repo.save(patient)
    jwt_token = PyJWTTokenService().create_access_token({"sub": str(patient.id)})

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_service_repository] = lambda: service_repo
    app.dependency_overrides[get_token_repository] = lambda: token_repo
    app.dependency_overrides[get_sanction_repository] = _SanctionRepo
    app.dependency_overrides[get_appointment_uow] = _UoW
    app.dependency_overrides[get_queue_notifier] = lambda: ws_notifier
    app.dependency_overrides[get_schedule_quota_provider] = _ScheduleProvider

    try:
        with TestClient(app) as client:
            with client.websocket_connect(
                f"/api/v1/appointments/ws/queue/{service_id}"
            ) as websocket:
                resp = client.post(
                    "/api/v1/appointments/tokens",
                    headers={"Authorization": f"Bearer {jwt_token}"},
                    json={
                        "service_id": str(service_id),
                        "doctor_id": str(doctor.id),
                        "target_date": "2026-12-05",
                    },
                )
                assert resp.status_code == 201

                event = websocket.receive_json()
                assert event["event"] == "QUEUE_UPDATED"
                assert event["service_id"] == str(service_id)
                assert event["current_serving_number"] == 0
                assert event["total_tokens_issued"] == 1
                assert "timestamp" in event
    finally:
        app.dependency_overrides.clear()

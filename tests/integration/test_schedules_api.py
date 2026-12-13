"""API integration tests for Doctor Schedules & Quotas (CU-06 / B-005)."""

from __future__ import annotations

import uuid
from datetime import date, time
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.data.schedule_provider import ScheduleRepositoryQuotaProvider
from src.features.appointments.domain.models import EstadoFicha, FichaMedica, SancionPaciente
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
from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.domain.models import DayOfWeekEnum, HorarioAtencion, ServicioMedico
from src.features.services.domain.ports import (
    IActiveReservationChecker,
    IScheduleRepository,
    IServiceRepository,
)
from src.features.services.presentation.routes import (
    get_service_repository,
    get_service_unit_of_work,
)
from src.features.services.presentation.schedules_routes import (
    get_active_reservation_checker,
    get_schedule_repository,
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


class _InMemServiceRepo(IServiceRepository):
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


class _InMemScheduleRepo(IScheduleRepository):
    def __init__(self) -> None:
        self.blocks: List[HorarioAtencion] = []

    def get_by_doctor(self, doctor_id: uuid.UUID) -> List[HorarioAtencion]:
        return [b for b in self.blocks if b.doctor_id == doctor_id and b.is_active]

    def get_for_doctor_and_day(self, doctor_id: uuid.UUID, day_of_week: DayOfWeekEnum) -> List[HorarioAtencion]:
        return [b for b in self.blocks if b.doctor_id == doctor_id and b.day_of_week == day_of_week and b.is_active]

    def save_many(self, schedules: List[HorarioAtencion]) -> None:
        self.blocks.extend(schedules)


class _InMemServiceUoW(IServiceUnitOfWork):
    def __enter__(self) -> _InMemServiceUoW:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


class _FlagReservationChecker(IActiveReservationChecker):
    def __init__(self) -> None:
        self.has_bookings = False

    def find_schedule_change_conflict(self, block, from_date):
        from src.features.services.domain.ports import ScheduleChangeConflict

        return ScheduleChangeConflict(from_date, "active_reservations") if self.has_bookings else None


class _InMemTokenRepo(ITokenRepository):
    def __init__(self) -> None:
        self.tokens: Dict[uuid.UUID, FichaMedica] = {}
        self.counters: Dict[tuple, int] = {}

    def save(self, token: FichaMedica) -> None:
        self.tokens[token.id] = token

    def find_by_id(self, token_id: uuid.UUID) -> Optional[FichaMedica]:
        return self.tokens.get(token_id)

    def find_active_by_patient_and_service(self, paciente_id: uuid.UUID, service_id: str) -> Optional[FichaMedica]:
        return None

    def acquire_next_token_number(self, service_id: str, doctor_id: uuid.UUID, target_date: date, max_quota: int) -> int:
        from src.features.appointments.domain.exceptions import CuposAgotadosError

        key = (service_id, doctor_id, target_date)
        current = self.counters.get(key, 0)
        if current >= max_quota:
            raise CuposAgotadosError()
        self.counters[key] = current + 1
        return current + 1

    def count_tokens_ahead(self, token: FichaMedica) -> int:
        return 0

    def get_queue_snapshot(self, service_id: str, target_date: date) -> QueueSnapshot:
        return QueueSnapshot(service_id=service_id, current_serving_number=0, total_tokens_issued=0, tokens_in_line=0)

    def find_pending_alert_tokens(self, service_id: str, target_date: date) -> List[FichaMedica]:
        return []


class _InMemSanctionRepo(ISanctionRepository):
    def find_active_for_patient(self, paciente_id: uuid.UUID, current_time=None) -> Optional[SancionPaciente]:
        return None

    def find_by_id(self, sanction_id: uuid.UUID) -> Optional[SancionPaciente]:
        return None

    def find_by_appointment_id(self, appointment_id: uuid.UUID) -> Optional[SancionPaciente]:
        return None

    def save(self, sanction: SancionPaciente) -> None:
        pass


class _InMemApptUoW(IAppointmentUnitOfWork):
    def __enter__(self) -> _InMemApptUoW:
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


@pytest.fixture()
def env():
    user_repo = _InMemUserRepo()
    service_repo = _InMemServiceRepo()
    schedule_repo = _InMemScheduleRepo()
    service_uow = _InMemServiceUoW()
    checker = _FlagReservationChecker()
    token_repo = _InMemTokenRepo()
    sanction_repo = _InMemSanctionRepo()
    appt_uow = _InMemApptUoW()
    notifier = _NoOpNotifier()
    quota_provider = ScheduleRepositoryQuotaProvider(schedule_repo)

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_service_repository] = lambda: service_repo
    app.dependency_overrides[get_schedule_repository] = lambda: schedule_repo
    app.dependency_overrides[get_service_unit_of_work] = lambda: service_uow
    app.dependency_overrides[get_active_reservation_checker] = lambda: checker
    app.dependency_overrides[get_token_repository] = lambda: token_repo
    app.dependency_overrides[get_sanction_repository] = lambda: sanction_repo
    app.dependency_overrides[get_appointment_uow] = lambda: appt_uow
    app.dependency_overrides[get_queue_notifier] = lambda: notifier
    app.dependency_overrides[get_schedule_quota_provider] = lambda: quota_provider

    yield {
        "client": TestClient(app),
        "jwt": PyJWTTokenService(),
        "user_repo": user_repo,
        "service_repo": service_repo,
        "schedule_repo": schedule_repo,
        "checker": checker,
    }
    app.dependency_overrides.clear()


def _seed_user(user_repo: _InMemUserRepo, jwt: PyJWTTokenService, role: str, email: str) -> tuple[User, dict]:
    user = User(id=uuid.uuid4(), email=email, password_hash="x", role=role, is_active=True)
    user_repo.save(user)
    token = jwt.create_access_token({"sub": str(user.id), "email": user.email, "role": role})
    return user, {"Authorization": f"Bearer {token}"}


def test_bdd1_and_bdd5_configure_schedule_get_and_impact_token_reservation(env):
    doc, doc_headers = _seed_user(env["user_repo"], env["jwt"], "doctor", "doc@hospital.com")
    patient, patient_headers = _seed_user(env["user_repo"], env["jwt"], "patient", "pat@test.com")
    svc = ServicioMedico(nombre="Pediatría", descripcion="Atención infantil", requisitos="Carnet")
    env["service_repo"].save(svc)

    resp = env["client"].post(
        "/api/v1/doctors/schedules",
        json={
            "service_id": svc.id,
            "doctor_id": str(doc.id),
            "schedules": [
                {"day_of_week": "MONDAY", "start_time": "09:00:00", "end_time": "10:00:00", "max_tokens": 1}
            ],
        },
        headers=doc_headers,
    )
    assert resp.status_code == 201
    assert resp.json()["active_schedules_count"] == 1

    get_resp = env["client"].get(f"/api/v1/doctors/schedules/{doc.id}", headers=doc_headers)
    assert get_resp.status_code == 200
    assert len(get_resp.json()["schedules"]) == 1

    # Reserve 1st token on a Monday (2026-06-15) -> uses custom 09:00 start_time & max_tokens=1
    r1 = env["client"].post(
        "/api/v1/appointments/tokens",
        json={"service_id": svc.id, "doctor_id": str(doc.id), "target_date": "2026-06-15"},
        headers=patient_headers,
    )
    assert r1.status_code == 201
    assert r1.json()["estimated_time"].startswith("2026-06-15T09:00:00")

    # 2nd patient on Monday hits custom quota of 1 -> 400 (CuposAgotadosError)
    _, p2_headers = _seed_user(env["user_repo"], env["jwt"], "patient", "pat2@test.com")
    r2 = env["client"].post(
        "/api/v1/appointments/tokens",
        json={"service_id": svc.id, "doctor_id": str(doc.id), "target_date": "2026-06-15"},
        headers=p2_headers,
    )
    assert r2.status_code == 400


def test_bdd2_overlap_returns_409_and_bdd3_excess_capacity_returns_422(env):
    doc, doc_headers = _seed_user(env["user_repo"], env["jwt"], "doctor", "doc@hospital.com")
    svc = ServicioMedico(nombre="Neurología", descripcion="Desc", requisitos="Req")
    env["service_repo"].save(svc)

    # First block: MONDAY 08:00-12:00
    env["client"].post(
        "/api/v1/doctors/schedules",
        json={
            "service_id": svc.id,
            "doctor_id": str(doc.id),
            "schedules": [
                {"day_of_week": "MONDAY", "start_time": "08:00:00", "end_time": "12:00:00", "max_tokens": 8}
            ],
        },
        headers=doc_headers,
    )

    # Overlapping MONDAY 11:00-12:00 -> 409
    overlap_resp = env["client"].post(
        "/api/v1/doctors/schedules",
        json={
            "service_id": svc.id,
            "doctor_id": str(doc.id),
            "schedules": [
                {"day_of_week": "MONDAY", "start_time": "11:00:00", "end_time": "12:00:00", "max_tokens": 4}
            ],
        },
        headers=doc_headers,
    )
    assert overlap_resp.status_code == 409

    # Excess capacity: 1 hour (4 slots max) with 10 tokens -> 422
    cap_resp = env["client"].post(
        "/api/v1/doctors/schedules",
        json={
            "service_id": svc.id,
            "doctor_id": str(doc.id),
            "schedules": [
                {"day_of_week": "TUESDAY", "start_time": "08:00:00", "end_time": "09:00:00", "max_tokens": 10}
            ],
        },
        headers=doc_headers,
    )
    assert cap_resp.status_code == 422


def test_bdd4_active_reservations_400_and_rbac_403(env):
    doc1, doc1_headers = _seed_user(env["user_repo"], env["jwt"], "doctor", "doc1@hospital.com")
    doc2, doc2_headers = _seed_user(env["user_repo"], env["jwt"], "doctor", "doc2@hospital.com")
    svc = ServicioMedico(nombre="Dermatología", descripcion="Desc", requisitos="Req")
    env["service_repo"].save(svc)

    # Configure MONDAY initially
    env["client"].post(
        "/api/v1/doctors/schedules",
        json={
            "service_id": svc.id,
            "doctor_id": str(doc1.id),
            "schedules": [
                {"day_of_week": "MONDAY", "start_time": "08:00:00", "end_time": "10:00:00", "max_tokens": 4}
            ],
        },
        headers=doc1_headers,
    )

    # Active bookings block modification on MONDAY -> 400
    env["checker"].has_bookings = True
    existing = env["schedule_repo"].get_by_doctor(doc1.id)[0]
    resp_400 = env["client"].post(
        "/api/v1/doctors/schedules",
        json={
            "service_id": svc.id,
            "doctor_id": str(doc1.id),
            "schedules": [
                {"id": existing.id, "day_of_week": "MONDAY", "start_time": "14:00:00", "end_time": "16:00:00", "max_tokens": 4}
            ],
        },
        headers=doc1_headers,
    )
    assert resp_400.status_code == 400

    # Doctor 2 cannot modify Doctor 1's schedule -> 403
    resp_403 = env["client"].post(
        "/api/v1/doctors/schedules",
        json={
            "service_id": svc.id,
            "doctor_id": str(doc1.id),
            "schedules": [
                {"day_of_week": "WEDNESDAY", "start_time": "08:00:00", "end_time": "10:00:00", "max_tokens": 4}
            ],
        },
        headers=doc2_headers,
    )
    assert resp_403.status_code == 403


def test_doctor_discovers_assigned_service_before_creating_first_schedule(env):
    doctor, headers = _seed_user(env["user_repo"], env["jwt"], "doctor", "doctor@example.com")
    _, patient_headers = _seed_user(env["user_repo"], env["jwt"], "patient", "patient@example.com")
    service = ServicioMedico(nombre="Pediatria", descripcion="Consulta", requisitos="Carnet")
    env["service_repo"].save(service)
    doctor.especialidad_id = service.id
    env["user_repo"].save(doctor)
    expected = {"doctor_id": str(doctor.id), "service_id": service.id}

    client = env["client"]
    assert client.get("/api/v1/doctors/me").status_code == 401
    assert client.get("/api/v1/doctors/me", headers=patient_headers).status_code == 403

    me = client.get("/api/v1/doctors/me", headers=headers)
    assert me.status_code == 200
    assert me.json() == expected

    profile = client.get("/api/v1/usuarios/perfil", headers=headers)
    assert profile.status_code == 200
    assert {key: profile.json()[key] for key in expected} == expected

    path = f"/api/v1/doctors/schedules/{me.json()['doctor_id']}"
    schedules = client.get(path, headers=headers)
    assert schedules.status_code == 200
    assert schedules.json() == {**expected, "schedules": []}

    created = client.post(
        "/api/v1/doctors/schedules",
        headers=headers,
        json={
            **me.json(),
            "schedules": [
                {"day_of_week": "MONDAY", "start_time": "09:00:00", "end_time": "10:00:00", "max_tokens": 4},
            ],
        },
    )
    assert created.status_code == 201
    assert len(client.get(path, headers=headers).json()["schedules"]) == 1


def test_doctor_without_assigned_service_returns_null(env):
    doctor, headers = _seed_user(env["user_repo"], env["jwt"], "doctor", "unassigned@example.com")
    client = env["client"]
    expected = {"doctor_id": str(doctor.id), "service_id": None}
    assert client.get("/api/v1/doctors/me", headers=headers).json() == expected
    assert client.get(f"/api/v1/doctors/schedules/{doctor.id}", headers=headers).json() == {
        **expected, "schedules": [],
    }

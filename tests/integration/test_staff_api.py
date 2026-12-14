"""Integration tests for Hospital Staff User Management (/api/v1/admin/users)."""

from __future__ import annotations

import uuid
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from src.features.services.domain.models import ServicioMedico
from src.features.services.domain.ports import IServiceRepository
from src.features.services.presentation.routes import get_service_repository
from src.features.users.application.ports import IUnitOfWork
from src.features.users.data.auth.bcrypt_hasher import BcryptPasswordHasher
from src.features.users.data.auth.jwt_service import PyJWTTokenService
from src.features.users.data.email_notifier import MockEmailService
from src.features.users.domain.models import User
from src.features.users.domain.ports import IEmailService, IStaffRepository, IUserRepository
from src.features.users.presentation.admin_routes import (
    get_email_service,
    get_staff_repository,
)
from src.features.users.presentation.routes import (
    get_password_hasher,
    get_unit_of_work,
    get_user_repository,
)
from src.main import app


class InMemoryUserStaffRepository(IUserRepository, IStaffRepository):
    def __init__(self) -> None:
        self.users: Dict[uuid.UUID, User] = {}

    def save(self, user: User) -> None:
        self.users[user.id] = user

    def find_by_id(self, user_id: uuid.UUID) -> Optional[User]:
        return self.users.get(user_id)

    def find_by_email(self, email: str) -> Optional[User]:
        for user in self.users.values():
            if user.email == email:
                return user
        return None

    def delete(self, user_id: uuid.UUID) -> None:
        self.users.pop(user_id, None)

    def list_staff(
        self,
        role: Optional[str] = None,
        is_active: Optional[bool] = None,
    ) -> List[User]:
        items = [u for u in self.users.values() if u.role in {"doctor", "admin"}]
        if role is not None:
            items = [u for u in items if u.role == role]
        if is_active is not None:
            items = [u for u in items if u.is_active is is_active]
        return items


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


class FakeUnitOfWork(IUnitOfWork):
    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False

    def __enter__(self) -> IUnitOfWork:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is not None:
            self.rollback()

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


class CapturingEmailService(IEmailService):
    def __init__(self, should_succeed: bool = True) -> None:
        self.should_succeed = should_succeed
        self.deliveries: List[dict] = []

    def send_credentials_email(self, email: str, temp_password: str, user_name: str) -> bool:
        if not self.should_succeed:
            return False
        self.deliveries.append(
            {"email": email, "temp_password": temp_password, "user_name": user_name}
        )
        return True


@pytest.fixture
def staff_setup():
    user_repo = InMemoryUserStaffRepository()
    service_repo = InMemoryServiceRepository()
    uow = FakeUnitOfWork()
    hasher = BcryptPasswordHasher()
    email_service = CapturingEmailService(should_succeed=True)
    token_service = PyJWTTokenService()

    specialty_id = str(uuid.uuid4())
    service_repo.save(
        ServicioMedico(
            id=specialty_id,
            nombre="Pediatría",
            descripcion="Atención infantil",
            requisitos="Carnet",
            is_active=True,
        )
    )

    admin_user = User(
        id=uuid.uuid4(),
        persona_id=None,
        email="admin@mificha.com",
        password_hash=hasher.hash("AdminPass123!"),
        role="admin",
        full_name="Admin Hospital",
    )
    patient_user = User(
        id=uuid.uuid4(),
        persona_id=uuid.uuid4(),
        email="patient@mificha.com",
        password_hash=hasher.hash("PatientPass123!"),
        role="patient",
    )
    existing_doctor = User(
        id=uuid.uuid4(),
        persona_id=None,
        email="existing.doctor@mificha.com",
        password_hash=hasher.hash("DoctorPass123!"),
        role="doctor",
        full_name="Dr. Existente",
        especialidad_id=specialty_id,
    )
    for user in (admin_user, patient_user, existing_doctor):
        user_repo.save(user)

    tokens = {
        "admin": token_service.create_access_token({"sub": str(admin_user.id)}),
        "patient": token_service.create_access_token({"sub": str(patient_user.id)}),
        "doctor": token_service.create_access_token({"sub": str(existing_doctor.id)}),
    }

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_staff_repository] = lambda: user_repo
    app.dependency_overrides[get_service_repository] = lambda: service_repo
    app.dependency_overrides[get_unit_of_work] = lambda: uow
    app.dependency_overrides[get_password_hasher] = lambda: hasher
    app.dependency_overrides[get_email_service] = lambda: email_service

    with TestClient(app) as client:
        yield {
            "client": client,
            "tokens": tokens,
            "specialty_id": specialty_id,
            "user_repo": user_repo,
            "email_service": email_service,
            "existing_doctor": existing_doctor,
        }

    app.dependency_overrides.clear()


def test_admin_creates_doctor_and_can_login_with_temp_password(staff_setup) -> None:
    """BDD Scenario 1: Admin creates doctor with active specialty & temp credentials."""
    client = staff_setup["client"]
    admin_token = staff_setup["tokens"]["admin"]
    specialty_id = staff_setup["specialty_id"]
    email_service = staff_setup["email_service"]

    response = client.post(
        "/api/v1/admin/users",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "full_name": "Dr. Carlos Mendoza",
            "email": "carlos.mendoza@mificha.com",
            "role": "doctor",
            "especialidad_id": specialty_id,
        },
    )

    assert response.status_code == 201
    data = response.json()
    assert data["email"] == "carlos.mendoza@mificha.com"
    assert data["role"] == "doctor"
    assert data["especialidad_id"] == specialty_id
    assert data["must_change_password"] is True
    assert data["email_status"] == "SENT"
    assert len(email_service.deliveries) == 1

    # Verify temporary password works on /api/v1/auth/login and flags must_change_password
    temp_password = email_service.deliveries[0]["temp_password"]
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "carlos.mendoza@mificha.com", "password": temp_password},
    )
    assert login_resp.status_code == 200
    assert login_resp.json()["must_change_password"] is True


def test_create_doctor_without_specialty_returns_422(staff_setup) -> None:
    """BDD Scenario 2: Doctor creation without especialidad_id returns 422."""
    client = staff_setup["client"]
    admin_token = staff_setup["tokens"]["admin"]

    response = client.post(
        "/api/v1/admin/users",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "full_name": "Dr. Sin Especialidad",
            "email": "no.spec@mificha.com",
            "role": "doctor",
            "especialidad_id": None,
        },
    )

    assert response.status_code == 422
    assert (
        response.json()["detail"]
        == "Es obligatorio asignar una especialidad médica válida para la cuenta de Doctor"
    )


def test_create_staff_duplicate_email_returns_409(staff_setup) -> None:
    """BDD Scenario 3: Duplicate email returns 409 Conflict."""
    client = staff_setup["client"]
    admin_token = staff_setup["tokens"]["admin"]
    specialty_id = staff_setup["specialty_id"]

    response = client.post(
        "/api/v1/admin/users",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "full_name": "Dr. Duplicado",
            "email": "existing.doctor@mificha.com",
            "role": "doctor",
            "especialidad_id": specialty_id,
        },
    )

    assert response.status_code == 409
    assert (
        response.json()["detail"] == "El correo electrónico ya se encuentra registrado"
    )


def test_create_staff_email_failure_marks_pending_retry_and_resends(staff_setup) -> None:
    """BDD Scenario 4: Email failure preserves account as PENDING_RETRY; resend recovers."""
    client = staff_setup["client"]
    admin_token = staff_setup["tokens"]["admin"]
    specialty_id = staff_setup["specialty_id"]

    app.dependency_overrides[get_email_service] = lambda: MockEmailService(
        should_succeed=False
    )

    create_resp = client.post(
        "/api/v1/admin/users",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "full_name": "Dr. Fallo Correo",
            "email": "retry.doc@mificha.com",
            "role": "doctor",
            "especialidad_id": specialty_id,
        },
    )

    assert create_resp.status_code == 201
    created_data = create_resp.json()
    assert created_data["email_status"] == "PENDING_RETRY"

    # Switch back to working email service and retry
    app.dependency_overrides[get_email_service] = lambda: staff_setup["email_service"]
    resend_resp = client.post(
        f"/api/v1/admin/users/{created_data['user_id']}/resend-email",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resend_resp.status_code == 200
    assert resend_resp.json()["email_status"] == "SENT"


def test_admin_deactivates_doctor_blocks_login_and_tokens(staff_setup) -> None:
    """BDD Scenario 5: Logical inactivation preserves record and blocks auth."""
    client = staff_setup["client"]
    admin_token = staff_setup["tokens"]["admin"]
    doctor = staff_setup["existing_doctor"]
    doctor_token = staff_setup["tokens"]["doctor"]
    user_repo = staff_setup["user_repo"]

    patch_resp = client.patch(
        f"/api/v1/admin/users/{doctor.id}/status",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"is_active": False},
    )

    assert patch_resp.status_code == 200
    assert patch_resp.json()["is_active"] is False
    assert user_repo.find_by_id(doctor.id) is not None

    # Inactive doctor cannot authenticate or use existing JWT
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": doctor.email, "password": "DoctorPass123!"},
    )
    assert login_resp.status_code == 403
    assert login_resp.json() == {
        "detail": {"code": "ACCOUNT_INACTIVE", "message": "Tu cuenta fue desactivada."}
    }
    wrong_password = client.post(
        "/api/v1/auth/login",
        json={"email": doctor.email, "password": "IncorrectPass123!"},
    )
    assert wrong_password.status_code == 401
    assert wrong_password.json() == {"detail": "Incorrect email or password"}

    services_resp = client.get(
        "/api/v1/services",
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert services_resp.status_code == 401


@pytest.mark.parametrize("role", ["patient", "doctor"])
def test_non_admin_forbidden_on_staff_management_endpoints(
    staff_setup, role: str
) -> None:
    """BDD Scenario 6: Non-admin users receive 403 Forbidden."""
    client = staff_setup["client"]
    token = staff_setup["tokens"][role]
    doctor = staff_setup["existing_doctor"]

    post_resp = client.post(
        "/api/v1/admin/users",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "full_name": "Unauthorized Attempt",
            "email": "unauth@mificha.com",
            "role": "admin",
        },
    )
    assert post_resp.status_code == 403
    assert (
        post_resp.json()["detail"]
        == "No tiene privilegios de Administrador para gestionar personal"
    )

    get_resp = client.get(
        "/api/v1/admin/users",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert get_resp.status_code == 403

    patch_resp = client.patch(
        f"/api/v1/admin/users/{doctor.id}/status",
        headers={"Authorization": f"Bearer {token}"},
        json={"is_active": False},
    )
    assert patch_resp.status_code == 403


def test_admin_lists_staff_with_role_and_active_filters(staff_setup) -> None:
    """GET /api/v1/admin/users filters by role and is_active, excluding patients."""
    client = staff_setup["client"]
    admin_token = staff_setup["tokens"]["admin"]

    resp = client.get(
        "/api/v1/admin/users?role=doctor&is_active=true",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["email"] == "existing.doctor@mificha.com"
    assert data[0]["role"] == "doctor"

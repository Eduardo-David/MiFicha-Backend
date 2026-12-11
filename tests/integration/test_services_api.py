"""Integration tests for /api/v1/services endpoints (CU-02)."""

from __future__ import annotations

import uuid
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.domain.models import ServicioMedico
from src.features.services.domain.ports import IServiceRepository
from src.features.services.presentation.routes import (
    get_service_repository,
    get_service_unit_of_work,
)
from src.features.users.data.auth.jwt_service import PyJWTTokenService
from src.features.users.domain.models import User
from src.features.users.domain.ports import IUserRepository
from src.features.users.presentation.routes import get_user_repository
from src.main import app


class InMemoryUserRepository(IUserRepository):
    """In-memory user repository double for role-based auth tests."""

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


class InMemoryServiceRepository(IServiceRepository):
    """In-memory medical service repository double."""

    def __init__(self) -> None:
        self.services: Dict[str, ServicioMedico] = {}

    def save(self, service: ServicioMedico) -> None:
        self.services[service.id] = service

    def find_by_id(self, service_id: str) -> Optional[ServicioMedico]:
        return self.services.get(service_id)

    def find_by_name_insensitive(self, nombre: str) -> Optional[ServicioMedico]:
        for service in self.services.values():
            if service.matches_name(nombre):
                return service
        return None

    def list_all(self, active_only: bool = False) -> List[ServicioMedico]:
        items = list(self.services.values())
        if active_only:
            return [item for item in items if item.is_active]
        return items


class FakeServiceUnitOfWork(IServiceUnitOfWork):
    """Fake Unit of Work for isolated API tests."""

    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False

    def __enter__(self) -> IServiceUnitOfWork:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is not None:
            self.rollback()

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


@pytest.fixture
def services_setup():
    user_repo = InMemoryUserRepository()
    service_repo = InMemoryServiceRepository()
    uow = FakeServiceUnitOfWork()
    token_service = PyJWTTokenService()

    admin_user = User(
        id=uuid.uuid4(),
        persona_id=uuid.uuid4(),
        email="admin@mificha.com",
        password_hash="hashed",
        role="admin",
    )
    patient_user = User(
        id=uuid.uuid4(),
        persona_id=uuid.uuid4(),
        email="patient@mificha.com",
        password_hash="hashed",
        role="patient",
    )
    doctor_user = User(
        id=uuid.uuid4(),
        persona_id=uuid.uuid4(),
        email="doctor@mificha.com",
        password_hash="hashed",
        role="doctor",
    )
    dev_user = User(
        id=uuid.uuid4(),
        persona_id=uuid.uuid4(),
        email="dev@mificha.com",
        password_hash="hashed",
        role="dev",
    )

    for user in (admin_user, patient_user, doctor_user, dev_user):
        user_repo.save(user)

    tokens = {
        "admin": token_service.create_access_token({"sub": str(admin_user.id)}),
        "patient": token_service.create_access_token({"sub": str(patient_user.id)}),
        "doctor": token_service.create_access_token({"sub": str(doctor_user.id)}),
        "dev": token_service.create_access_token({"sub": str(dev_user.id)}),
    }

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_service_repository] = lambda: service_repo
    app.dependency_overrides[get_service_unit_of_work] = lambda: uow

    with TestClient(app) as client:
        yield {
            "client": client,
            "tokens": tokens,
            "service_repo": service_repo,
            "user_repo": user_repo,
            "uow": uow,
        }

    app.dependency_overrides.clear()


def test_admin_creates_medical_service_success(services_setup) -> None:
    """BDD Scenario 1: Admin successfully creates a new medical service."""
    client = services_setup["client"]
    admin_token = services_setup["tokens"]["admin"]

    response = client.post(
        "/api/v1/services",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "nombre": "Pediatría",
            "descripcion": "Atención médica infantil",
            "requisitos": "Carnet de vacunación",
        },
    )

    assert response.status_code == 201
    data = response.json()
    assert data["id"]
    assert data["nombre"] == "Pediatría"
    assert data["descripcion"] == "Atención médica infantil"
    assert data["requisitos"] == "Carnet de vacunación"
    assert data["is_active"] is True
    assert "created_at" in data


def test_admin_duplicate_service_name_returns_409(services_setup) -> None:
    """BDD Scenario 2: Rejection of case-insensitive duplicate service name (E1)."""
    client = services_setup["client"]
    admin_token = services_setup["tokens"]["admin"]
    service_repo = services_setup["service_repo"]

    service_repo.save(
        ServicioMedico(
            id="serv-pediatria",
            nombre="Pediatría",
            descripcion="Atención médica infantil",
            requisitos="Carnet de vacunación",
        )
    )

    response = client.post(
        "/api/v1/services",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "nombre": "pediatría",
            "descripcion": "Atención médica infantil actualizada",
            "requisitos": "Carnet de vacunación",
        },
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "El servicio ya se encuentra registrado"}


def test_admin_inactivates_and_reactivates_service_rn02(services_setup) -> None:
    """BDD Scenario 3: Logical inactivation preserves record (RN-02)."""
    client = services_setup["client"]
    admin_token = services_setup["tokens"]["admin"]
    service_repo = services_setup["service_repo"]

    service_repo.save(
        ServicioMedico(
            id="serv-123",
            nombre="Odontología",
            descripcion="Atención odontológica general",
            requisitos="Cédula de identidad",
            is_active=True,
        )
    )

    inactivate_resp = client.patch(
        "/api/v1/services/serv-123/status",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"is_active": False},
    )

    assert inactivate_resp.status_code == 200
    assert inactivate_resp.json()["id"] == "serv-123"
    assert inactivate_resp.json()["is_active"] is False

    # Verify record still exists in repository (no physical deletion)
    persisted = service_repo.find_by_id("serv-123")
    assert persisted is not None
    assert persisted.is_active is False

    reactivate_resp = client.patch(
        "/api/v1/services/serv-123/status",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"is_active": True},
    )
    assert reactivate_resp.status_code == 200
    assert reactivate_resp.json()["is_active"] is True


@pytest.mark.parametrize("role", ["patient", "doctor", "dev"])
def test_non_admin_forbidden_on_create_and_status_update(
    services_setup, role: str
) -> None:
    """BDD Scenario 4: Non-admin authenticated users receive 403 Forbidden."""
    client = services_setup["client"]
    token = services_setup["tokens"][role]
    service_repo = services_setup["service_repo"]
    service_repo.save(
        ServicioMedico(
            id="serv-999",
            nombre="Traumatología",
            descripcion="Atención traumatológica",
            requisitos="Radiografía previa",
        )
    )

    create_resp = client.post(
        "/api/v1/services",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "nombre": "Neurología",
            "descripcion": "Atención neurológica",
            "requisitos": "Referencia médica",
        },
    )
    assert create_resp.status_code == 403
    assert "insufficient privileges" in create_resp.json()["detail"].lower()

    patch_resp = client.patch(
        "/api/v1/services/serv-999/status",
        headers={"Authorization": f"Bearer {token}"},
        json={"is_active": False},
    )
    assert patch_resp.status_code == 403
    assert "insufficient privileges" in patch_resp.json()["detail"].lower()


def test_mobile_client_queries_active_services_catalog(services_setup) -> None:
    """BDD Scenario 5: Authenticated mobile user lists active and full catalog."""
    client = services_setup["client"]
    patient_token = services_setup["tokens"]["patient"]
    service_repo = services_setup["service_repo"]

    service_repo.save(
        ServicioMedico(
            id="s-1",
            nombre="Pediatría",
            descripcion="Atención infantil",
            requisitos="Carnet de vacunación",
            is_active=True,
        )
    )
    service_repo.save(
        ServicioMedico(
            id="s-2",
            nombre="Cardiología",
            descripcion="Atención cardiovascular",
            requisitos="Electrocardiograma",
            is_active=True,
        )
    )
    service_repo.save(
        ServicioMedico(
            id="s-3",
            nombre="Dermatología",
            descripcion="Atención dermatológica",
            requisitos="Cédula de identidad",
            is_active=False,
        )
    )

    active_resp = client.get(
        "/api/v1/services?active_only=true",
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert active_resp.status_code == 200
    active_data = active_resp.json()
    assert len(active_data) == 2
    assert [item["nombre"] for item in active_data] == ["Pediatría", "Cardiología"]

    all_resp = client.get(
        "/api/v1/services",
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert all_resp.status_code == 200
    assert len(all_resp.json()) == 3


def test_update_status_non_existent_service_returns_404(services_setup) -> None:
    """PATCH /api/v1/services/{id}/status returns 404 when service does not exist."""
    client = services_setup["client"]
    admin_token = services_setup["tokens"]["admin"]

    response = client.patch(
        "/api/v1/services/does-not-exist/status",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"is_active": False},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Servicio medico no encontrado"}


def test_services_cors_preflight_allows_web_portal() -> None:
    """Web admin portal CORS preflight OPTIONS works for /api/v1/services."""
    with TestClient(app) as client:
        response = client.options(
            "/api/v1/services",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type,Authorization",
            },
        )

    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "*"


def test_admin_patches_service_description_and_requirements(services_setup):
    client = services_setup["client"]
    admin = {"Authorization": f"Bearer {services_setup['tokens']['admin']}"}
    created = client.post("/api/v1/services", headers=admin, json={
        "nombre": "Pediatria", "descripcion": "Consulta inicial", "requisitos": "Carnet",
    }).json()
    url = f"/api/v1/services/{created['id']}"
    response = client.patch(url, headers=admin, json={"descripcion": "Consulta y controles"})
    assert response.status_code == 200
    assert response.json() == {**created, "descripcion": "Consulta y controles"}
    response = client.patch(url, headers=admin, json={"requisitos": "Carnet y referencia"})
    assert response.status_code == 200
    assert response.json()["requisitos"] == "Carnet y referencia"
    assert response.json()["descripcion"] == "Consulta y controles"
    assert client.patch(url, headers=admin, json={}).status_code == 422
    assert client.patch(url, headers=admin, json={"descripcion": " "}).status_code == 422
    assert client.patch("/api/v1/services/missing", headers=admin, json={"requisitos": "Carnet"}).status_code == 404

"""Failure, authorization, and error-boundary tests for /api/v1/services."""

from __future__ import annotations

import uuid
from typing import Dict, List, Optional
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.data.repositories import SqlAlchemyServiceRepository
from src.features.services.domain.exceptions import DuplicateServiceError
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


class EmptyUserRepository(IUserRepository):
    def save(self, user: User) -> None:
        pass

    def find_by_id(self, user_id: uuid.UUID) -> Optional[User]:
        return None

    def find_by_email(self, email: str) -> Optional[User]:
        return None

    def delete(self, user_id: uuid.UUID) -> None:
        pass


class InMemoryUserRepository(IUserRepository):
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
        return list(self.services.values())


class FakeServiceUnitOfWork(IServiceUnitOfWork):
    def __enter__(self) -> IServiceUnitOfWork:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


@pytest.fixture
def admin_client():
    user_repo = InMemoryUserRepository()
    admin = User(
        id=uuid.uuid4(),
        persona_id=uuid.uuid4(),
        email="admin@mificha.com",
        password_hash="hashed",
        role="admin",
    )
    user_repo.save(admin)
    token = PyJWTTokenService().create_access_token({"sub": str(admin.id)})

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_service_repository] = InMemoryServiceRepository
    app.dependency_overrides[get_service_unit_of_work] = FakeServiceUnitOfWork

    with TestClient(app) as client:
        yield client, token

    app.dependency_overrides.clear()


def test_missing_token_returns_401_on_all_service_endpoints() -> None:
    """Missing Authorization header must consistently return 401 Unauthorized."""
    app.dependency_overrides[get_user_repository] = EmptyUserRepository
    app.dependency_overrides[get_service_repository] = InMemoryServiceRepository
    app.dependency_overrides[get_service_unit_of_work] = FakeServiceUnitOfWork

    try:
        with TestClient(app) as client:
            get_resp = client.get("/api/v1/services")
            post_resp = client.post(
                "/api/v1/services",
                json={
                    "nombre": "Pediatría",
                    "descripcion": "Atención infantil",
                    "requisitos": "Carnet",
                },
            )
            patch_resp = client.patch(
                "/api/v1/services/serv-1/status",
                json={"is_active": False},
            )

        assert get_resp.status_code == 401
        assert post_resp.status_code == 401
        assert patch_resp.status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_invalid_expired_or_orphan_token_returns_401() -> None:
    """Expired, malformed, or deleted-user tokens are rejected with 401."""
    app.dependency_overrides[get_user_repository] = EmptyUserRepository
    app.dependency_overrides[get_service_repository] = InMemoryServiceRepository
    app.dependency_overrides[get_service_unit_of_work] = FakeServiceUnitOfWork

    expired_token = PyJWTTokenService(expire_minutes=-5).create_access_token(
        {"sub": str(uuid.uuid4())}
    )
    orphan_user_token = PyJWTTokenService().create_access_token(
        {"sub": str(uuid.uuid4())}
    )
    non_uuid_sub_token = PyJWTTokenService().create_access_token({"sub": "not-a-uuid"})

    try:
        with TestClient(app) as client:
            for token in (
                "invalid.token.value",
                expired_token,
                orphan_user_token,
                non_uuid_sub_token,
            ):
                resp = client.get(
                    "/api/v1/services",
                    headers={"Authorization": f"Bearer {token}"},
                )
                assert resp.status_code == 401
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "payload",
    [
        {"nombre": "ab", "descripcion": "Descripción válida", "requisitos": "Carnet"},
        {"nombre": "   ", "descripcion": "Descripción válida", "requisitos": "Carnet"},
        {"nombre": "Pediatría", "descripcion": "Desc", "requisitos": "Carnet"},
        {"nombre": "Pediatría", "descripcion": "Descripción válida", "requisitos": "ab"},
    ],
)
def test_create_service_invalid_payload_returns_422(admin_client, payload: dict) -> None:
    """Validation errors return 422 without leaking server details."""
    client, token = admin_client

    response = client.post(
        "/api/v1/services",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
    )

    assert response.status_code == 422


def test_sqlalchemy_repository_maps_integrity_error_to_duplicate_service_error() -> None:
    """Infrastructure IntegrityError is translated cleanly into DuplicateServiceError."""
    session = MagicMock()
    session.exec.return_value.first.return_value = None
    session.flush.side_effect = IntegrityError("INSERT", {}, Exception("duplicate key"))

    repo = SqlAlchemyServiceRepository(session)
    service = ServicioMedico(
        id="serv-dup",
        nombre="Pediatría",
        descripcion="Atención infantil",
        requisitos="Carnet de vacunación",
    )

    with pytest.raises(DuplicateServiceError) as exc_info:
        repo.save(service)

    assert str(exc_info.value) == "El servicio ya se encuentra registrado"
    session.rollback.assert_called_once()

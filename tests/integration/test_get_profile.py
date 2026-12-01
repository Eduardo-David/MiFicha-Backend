"""Integration tests for GET /api/v1/usuarios/perfil and CORS headers."""

import uuid
from datetime import date, datetime, timezone
import pytest
from fastapi.testclient import TestClient

from src.main import app
from src.features.users.domain.models import Persona, User
from src.features.users.domain.ports import IPersonaRepository, IUserRepository
from src.features.users.data.auth.jwt_service import PyJWTTokenService
from src.features.users.presentation.routes import (
    get_persona_repository,
    get_user_repository,
)


class InMemoryUserRepository(IUserRepository):
    def __init__(self):
        self.users = {}

    def save(self, user: User) -> None:
        self.users[user.id] = user

    def find_by_id(self, user_id: uuid.UUID):
        return self.users.get(user_id)

    def find_by_email(self, email: str):
        for u in self.users.values():
            if u.email == email:
                return u
        return None

    def delete(self, user_id: uuid.UUID) -> None:
        if user_id in self.users:
            del self.users[user_id]


class InMemoryPersonaRepository(IPersonaRepository):
    def __init__(self):
        self.personas = {}

    def save(self, persona: Persona) -> None:
        self.personas[persona.id] = persona

    def find_by_id(self, persona_id: uuid.UUID):
        return self.personas.get(persona_id)

    def find_by_identity_card(self, identity_card: str):
        for p in self.personas.values():
            if p.identity_card == identity_card:
                return p
        return None

    def delete(self, persona_id: uuid.UUID) -> None:
        if persona_id in self.personas:
            del self.personas[persona_id]


@pytest.fixture
def profile_setup():
    user_repo = InMemoryUserRepository()
    persona_repo = InMemoryPersonaRepository()

    persona = Persona(
        id=uuid.uuid4(),
        first_name="Laura",
        last_name="Mendez",
        identity_card="7654321-1A",
        birth_date=date(1995, 3, 12),
        phone="76543210",
    )
    persona_repo.save(persona)

    user = User(
        id=uuid.uuid4(),
        persona_id=persona.id,
        email="laura.mendez@example.com",
        password_hash="hashed",
        role="patient",
        last_profile_update=datetime.now(timezone.utc),
    )
    user_repo.save(user)

    token = PyJWTTokenService().create_access_token({"sub": str(user.id)})

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_persona_repository] = lambda: persona_repo

    with TestClient(app) as test_client:
        yield {
            "client": test_client,
            "token": token,
            "user": user,
            "persona": persona,
        }

    app.dependency_overrides.clear()


def test_get_profile_success(profile_setup):
    """GET /api/v1/usuarios/perfil returns authenticated user details."""
    client = profile_setup["client"]
    token = profile_setup["token"]
    user = profile_setup["user"]

    response = client.get(
        "/api/v1/usuarios/perfil",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(user.id)
    assert data["email"] == "laura.mendez@example.com"
    assert data["role"] == "patient"
    assert data["first_name"] == "Laura"
    assert data["last_name"] == "Mendez"
    assert data["identity_card"] == "7654321-1A"
    assert data["birth_date"] == "1995-03-12"
    assert data["phone"] == "76543210"
    assert data["last_profile_update"] is not None


def test_get_profile_unauthorized(profile_setup):
    """GET /api/v1/usuarios/perfil rejects missing or invalid tokens."""
    client = profile_setup["client"]
    no_auth = client.get("/api/v1/usuarios/perfil")
    bad_auth = client.get(
        "/api/v1/usuarios/perfil",
        headers={"Authorization": "Bearer invalid.jwt.token"},
    )

    assert no_auth.status_code in (401, 403)
    assert bad_auth.status_code == 401


def test_cors_preflight_allows_frontend_origin():
    """CORS preflight OPTIONS request allows browser/frontend origins."""
    with TestClient(app) as client:
        response = client.options(
            "/api/v1/auth/login",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type,Authorization",
            },
        )

    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "*"

"""Unit tests for GetProfileUseCase."""

import uuid
from datetime import date, datetime, timezone
import pytest

from src.features.users.application.exceptions import InvalidCredentialsException
from src.features.users.application.get_profile_use_case import GetProfileUseCase
from src.features.users.domain.models import Persona, User
from src.features.users.domain.ports import IPersonaRepository, IUserRepository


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


def test_get_profile_success():
    """Retrieving profile returns combined User and Persona details."""
    user_repo = InMemoryUserRepository()
    persona_repo = InMemoryPersonaRepository()

    persona = Persona(
        id=uuid.uuid4(),
        first_name="Juan",
        last_name="Perez",
        identity_card="1234567-1B",
        birth_date=date(1990, 5, 20),
        phone="71234567",
    )
    persona_repo.save(persona)

    now = datetime.now(timezone.utc)
    user = User(
        id=uuid.uuid4(),
        persona_id=persona.id,
        email="juan.perez@example.com",
        password_hash="hashed",
        role="patient",
        last_profile_update=now,
    )
    user_repo.save(user)

    use_case = GetProfileUseCase(user_repo=user_repo, persona_repo=persona_repo)
    result = use_case.execute(user_id=user.id)

    assert result["id"] == user.id
    assert result["email"] == "juan.perez@example.com"
    assert result["role"] == "patient"
    assert result["first_name"] == "Juan"
    assert result["last_name"] == "Perez"
    assert result["identity_card"] == "1234567-1B"
    assert result["birth_date"] == date(1990, 5, 20)
    assert result["phone"] == "71234567"
    assert result["last_profile_update"] == now.isoformat()


def test_get_profile_user_not_found():
    """Non-existent user raises InvalidCredentialsException."""
    use_case = GetProfileUseCase(
        user_repo=InMemoryUserRepository(),
        persona_repo=InMemoryPersonaRepository(),
    )

    with pytest.raises(InvalidCredentialsException):
        use_case.execute(user_id=uuid.uuid4())

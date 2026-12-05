"""Unit tests for shared JWT + RBAC security dependencies."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Dict, Optional

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from src.core.security import (
    get_current_user,
    require_admin,
    require_doctor,
    require_patient,
    require_roles,
)
from src.features.users.data.auth.jwt_service import PyJWTTokenService
from src.features.users.domain.models import User
from src.features.users.domain.ports import IUserRepository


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


def _make_user(role: str) -> User:
    return User(
        id=uuid.uuid4(),
        persona_id=uuid.uuid4(),
        email=f"{role}@mificha.com",
        password_hash="hashed",
        role=role,
    )


def test_get_current_user_resolves_valid_token() -> None:
    repo = InMemoryUserRepository()
    user = _make_user("doctor")
    repo.save(user)

    token_service = PyJWTTokenService()
    token = token_service.create_access_token({"sub": str(user.id)})
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    resolved = get_current_user(
        credentials=creds,
        token_service=token_service,
        user_repo=repo,
    )
    assert resolved.id == user.id
    assert resolved.role == "doctor"


def test_get_current_user_rejects_missing_and_inactive_user() -> None:
    repo = InMemoryUserRepository()
    token_service = PyJWTTokenService()

    with pytest.raises(HTTPException) as missing_exc:
        get_current_user(
            credentials=None,
            token_service=token_service,
            user_repo=repo,
        )
    assert missing_exc.value.status_code == 401

    inactive_user = SimpleNamespace(
        id=uuid.uuid4(),
        role="patient",
        is_active=False,
    )
    repo.save(inactive_user)  # type: ignore[arg-type]
    token = token_service.create_access_token({"sub": str(inactive_user.id)})
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    with pytest.raises(HTTPException) as inactive_exc:
        get_current_user(
            credentials=creds,
            token_service=token_service,
            user_repo=repo,
        )
    assert inactive_exc.value.status_code == 401


def test_require_roles_enforces_single_multi_and_custom_detail() -> None:
    admin = _make_user("admin")
    doctor = _make_user("doctor")
    patient = _make_user("patient")

    assert require_admin(admin) is admin
    assert require_doctor(doctor) is doctor
    assert require_patient(patient) is patient

    doctor_or_admin = require_roles(
        "doctor",
        "admin",
        detail="No tiene autorización para gestionar agenda",
    )
    assert doctor_or_admin(doctor) is doctor
    assert doctor_or_admin(admin) is admin

    with pytest.raises(HTTPException) as forbidden_exc:
        doctor_or_admin(patient)
    assert forbidden_exc.value.status_code == 403
    assert forbidden_exc.value.detail == "No tiene autorización para gestionar agenda"


def test_require_roles_requires_at_least_one_role() -> None:
    with pytest.raises(ValueError):
        require_roles()

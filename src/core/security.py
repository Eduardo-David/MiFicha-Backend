"""Shared JWT authentication and Role-Based Access Control (RBAC) dependencies."""

from __future__ import annotations

import uuid
from typing import Callable, Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.features.users.application.exceptions import InvalidTokenException
from src.features.users.application.ports import ITokenService
from src.features.users.domain.models import User
from src.features.users.domain.ports import IUserRepository
from src.features.users.presentation.routes import (
    get_token_service,
    get_user_repository,
)

bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    token_service: ITokenService = Depends(get_token_service),
    user_repo: IUserRepository = Depends(get_user_repository),
) -> User:
    """Authenticate Bearer JWT and resolve the User entity via IUserRepository."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token is missing",
        )

    try:
        payload = token_service.verify_token(credentials.credentials)
        user_id_str = payload.get("sub")
        if not user_id_str:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid authentication token",
            )
        user_id = uuid.UUID(user_id_str)
    except (InvalidTokenException, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token",
        )

    user = user_repo.find_by_id(user_id)
    if user is None or not getattr(user, "is_active", True):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token",
        )
    return user


def require_roles(
    *allowed_roles: str,
    detail: Optional[str] = None,
) -> Callable[[User], User]:
    """Build a FastAPI dependency enforcing that current_user holds an allowed role."""
    if not allowed_roles:
        raise ValueError("At least one role must be specified in require_roles")

    roles_set = frozenset(allowed_roles)
    error_detail = (
        detail
        if detail is not None
        else f"Insufficient privileges: {' or '.join(allowed_roles)} role required"
    )

    def _role_guard(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in roles_set:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=error_detail,
            )
        return current_user

    return _role_guard


require_admin = require_roles("admin")
require_doctor = require_roles("doctor")
require_patient = require_roles("patient")

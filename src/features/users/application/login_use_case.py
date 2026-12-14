"""Login application use case.

Coordinates authentication flow between domain ports and token service,
strictly enforcing anti-timing attack protection and unified error handling.
"""

from __future__ import annotations

from typing import Any, Dict

from src.features.users.application.exceptions import AccountInactiveException, InvalidCredentialsException
from src.features.users.application.ports import ITokenService
from src.features.users.domain.ports import IPasswordHasher, IUserRepository

# Pre-calculated 12-round bcrypt hash to ensure constant time execution
# when user is not found in database (mitigating timing attacks).
_DUMMY_BCRYPT_HASH = "$2b$12$EUMXXqgwf/iFTgmqUrJfdesyDvD46i98UD0xqvqrzj8N1c0x9Xl7e"


class LoginUseCase:
    """Use case to authenticate a user and issue a JWT token."""

    def __init__(
        self,
        user_repo: IUserRepository,
        password_hasher: IPasswordHasher,
        token_service: ITokenService,
    ) -> None:
        self.user_repo = user_repo
        self.password_hasher = password_hasher
        self.token_service = token_service

    def authenticate(self, email: str, password: str) -> Dict[str, Any]:
        """Authenticate credentials and return the token, role, and password-change flag."""
        user = self.user_repo.find_by_email(email)

        if user is None:
            # Timing attack countermeasure: execute dummy check with identical cost
            self.password_hasher.verify(password, _DUMMY_BCRYPT_HASH)
            raise InvalidCredentialsException()

        if not self.password_hasher.verify(password, user.password_hash):
            raise InvalidCredentialsException()

        if not user.is_active:
            raise AccountInactiveException()

        access_token = self.token_service.create_access_token(
            {"sub": str(user.id), "role": user.role}
        )
        return {
            "access_token": access_token,
            "token_type": "bearer",
            "must_change_password": user.must_change_password,
            "role": user.role,
            "doctor_id": user.id if user.role == "doctor" else None,
            "service_id": user.especialidad_id if user.role == "doctor" else None,
        }

    def execute(self, email: str, password: str) -> str:
        """Authenticate user credentials and return an access token."""
        return self.authenticate(email=email, password=password)["access_token"]

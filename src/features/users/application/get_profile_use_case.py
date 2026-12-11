"""Get Profile application use case."""

from __future__ import annotations

import uuid
from typing import Any, Dict

from src.features.users.application.exceptions import InvalidCredentialsException
from src.features.users.domain.ports import IPersonaRepository, IUserRepository


class GetProfileUseCase:
    """Use case to retrieve the authenticated user's profile."""

    def __init__(
        self,
        user_repo: IUserRepository,
        persona_repo: IPersonaRepository,
    ) -> None:
        self.user_repo = user_repo
        self.persona_repo = persona_repo

    def execute(self, user_id: uuid.UUID) -> Dict[str, Any]:
        """Retrieve user and persona details for the authenticated user.

        Args:
            user_id: ID of the authenticated user.

        Returns:
            Dictionary containing user and persona profile information.

        Raises:
            InvalidCredentialsException: If the user is not found.
        """
        user = self.user_repo.find_by_id(user_id)
        if user is None:
            raise InvalidCredentialsException("User not found")

        persona = (
            self.persona_repo.find_by_id(user.persona_id)
            if user.persona_id is not None
            else None
        )

        return {
            "id": user.id,
            "email": user.email,
            "role": user.role,
            "doctor_id": user.id if user.role == "doctor" else None,
            "service_id": user.especialidad_id if user.role == "doctor" else None,
            "full_name": user.full_name or (
                " ".join(filter(None, (persona.first_name, persona.last_name))) if persona else None
            ),
            "consultorio": user.consultorio if user.role in ("doctor", "admin") else None,
            "must_change_password": user.must_change_password,
            "first_name": (persona.first_name or None) if persona else None,
            "last_name": (persona.last_name or None) if persona else None,
            "identity_card": persona.identity_card if persona else None,
            "birth_date": persona.birth_date if persona else None,
            "phone": persona.phone if persona else None,
            "last_profile_update": (
                user.last_profile_update.isoformat()
                if user.last_profile_update
                else None
            ),
        }

"""Patient Sanction Status Query Use Case (CU-08 / B-007)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from src.features.appointments.domain.ports import ISanctionRepository


class GetSanctionStatusUseCase:
    """Evaluate active suspension state and appeal eligibility for the caller."""

    def __init__(self, sanction_repo: ISanctionRepository) -> None:
        self.sanction_repo = sanction_repo

    def execute(
        self,
        paciente_id: uuid.UUID,
        current_time: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Return sanction status details, remaining hours, and appeal flag."""
        now = current_time or datetime.now(timezone.utc)
        sanction = self.sanction_repo.find_active_for_patient(
            paciente_id=paciente_id,
            current_time=now,
        )
        if sanction is None or not sanction.esta_activa(now):
            return {
                "has_active_sanction": False,
                "sanction_id": None,
                "start_time": None,
                "expires_at": None,
                "remaining_hours": 0.0,
                "can_appeal": False,
            }

        return {
            "has_active_sanction": True,
            "sanction_id": sanction.id,
            "start_time": sanction.start_time,
            "expires_at": sanction.expires_at,
            "remaining_hours": sanction.remaining_hours(now),
            "can_appeal": True,
        }

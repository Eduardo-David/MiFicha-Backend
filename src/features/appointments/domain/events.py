"""Pure domain events for Medical Appointments."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class InasistenciaRegistradaEvent:
    """Emitted when a patient is marked NO_ATENDIDO after tolerance expires (RN-07)."""

    paciente_id: uuid.UUID
    appointment_id: uuid.UUID
    timestamp: datetime

    @property
    def patient_id(self) -> uuid.UUID:
        """Alias matching CU-07 spec wording."""
        return self.paciente_id

    @property
    def token_id(self) -> uuid.UUID:
        """Alias matching CU-07 spec wording."""
        return self.appointment_id

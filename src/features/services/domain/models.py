"""Pure domain entities for Medical Services and Specialties.

Zero external dependencies: only Python standard library.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .exceptions import ServiceValidationError


def _generate_service_id() -> str:
    """Factory for string UUID service identifiers."""
    return str(uuid.uuid4())


@dataclass(slots=True)
class ServicioMedico:
    """Represents a medical service or specialty offered by the hospital.

    Business rules:
    - Required text fields (id, nombre, descripcion, requisitos) cannot be blank.
    - Deactivation is strictly logical (`is_active = False`) to preserve
      historical appointment records and tokens (RN-02).
    """

    id: str = field(default_factory=_generate_service_id)
    nombre: str = ""
    descripcion: str = ""
    requisitos: str = ""
    is_active: bool = True
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        """Normalize and validate domain invariants on construction."""
        self.id = self._require_non_empty(self.id, "id")
        self.nombre = self._require_non_empty(self.nombre, "nombre")
        self.descripcion = self._require_non_empty(self.descripcion, "descripcion")
        self.requisitos = self._require_non_empty(self.requisitos, "requisitos")

    @staticmethod
    def _require_non_empty(value: str, field_name: str) -> str:
        stripped = value.strip() if isinstance(value, str) else ""
        if not stripped:
            raise ServiceValidationError(
                f"{field_name} cannot be empty",
                field=field_name,
            )
        return stripped

    def inactivar(self) -> None:
        """Sets is_active to False. Preserves historical records (RN-02)."""
        self.is_active = False

    def activar(self) -> None:
        """Sets is_active to True."""
        self.is_active = True

    def cambiar_estado(self, is_active: bool) -> None:
        """Apply requested activation state using domain methods."""
        if is_active:
            self.activar()
        else:
            self.inactivar()

    def matches_name(self, name: str) -> bool:
        """Compare service names case-insensitively ignoring surrounding spaces."""
        return self.nombre.casefold() == name.strip().casefold()

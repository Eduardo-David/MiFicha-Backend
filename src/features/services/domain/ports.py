"""Ports (abstract interfaces) for the Medical Services bounded context.

Infrastructure adapters must implement these interfaces.
Zero external dependencies: only Python standard library.
"""

from __future__ import annotations

import abc
from typing import List, Optional

from .models import ServicioMedico


class IServiceRepository(abc.ABC):
    """Port for ServicioMedico persistence operations.

    Notice there is intentionally no physical delete method, enforcing RN-02.
    """

    @abc.abstractmethod
    def save(self, service: ServicioMedico) -> None:
        """Persist or update a ServicioMedico entity."""
        raise NotImplementedError

    @abc.abstractmethod
    def find_by_id(self, service_id: str) -> Optional[ServicioMedico]:
        """Find a medical service by its identifier."""
        raise NotImplementedError

    @abc.abstractmethod
    def find_by_name_insensitive(self, nombre: str) -> Optional[ServicioMedico]:
        """Find a medical service by name (case-insensitive)."""
        raise NotImplementedError

    @abc.abstractmethod
    def list_all(self, active_only: bool = False) -> List[ServicioMedico]:
        """Return all services, or only active ones when active_only is True."""
        raise NotImplementedError

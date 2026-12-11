"""Application use cases for Medical Services and Specialties (CU-02)."""

from __future__ import annotations

from dataclasses import replace
from typing import List, Optional

from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.domain.exceptions import (
    DuplicateServiceError,
    ServiceNotFoundError,
)
from src.features.services.domain.models import ServicioMedico
from src.features.services.domain.ports import IServiceRepository


def _persist_service(
    service_repo: IServiceRepository,
    service: ServicioMedico,
    uow: Optional[IServiceUnitOfWork],
) -> None:
    """Persist a service entity atomically when a unit of work is provided."""
    if uow is None:
        service_repo.save(service)
        return

    with uow:
        service_repo.save(service)
        uow.commit()


class CreateServiceUseCase:
    """Use case to register a new medical service or specialty."""

    def __init__(
        self,
        service_repo: IServiceRepository,
        uow: Optional[IServiceUnitOfWork] = None,
    ) -> None:
        self.service_repo = service_repo
        self.uow = uow

    def execute(
        self,
        nombre: str,
        descripcion: str,
        requisitos: str,
    ) -> ServicioMedico:
        """Create and persist a new medical service.

        Raises:
            ServiceValidationError: If required fields violate domain invariants.
            DuplicateServiceError: If a service with the same name already exists.
        """
        service = ServicioMedico(
            nombre=nombre,
            descripcion=descripcion,
            requisitos=requisitos,
        )

        if self.service_repo.find_by_name_insensitive(service.nombre) is not None:
            raise DuplicateServiceError()

        _persist_service(self.service_repo, service, self.uow)
        return service


class ListServicesUseCase:
    """Use case to list medical services for mobile catalog or admin web."""

    def __init__(self, service_repo: IServiceRepository) -> None:
        self.service_repo = service_repo

    def execute(self, active_only: bool = False) -> List[ServicioMedico]:
        """Return registered services, optionally filtering by active status."""
        return self.service_repo.list_all(active_only=active_only)


class UpdateServiceStatusUseCase:
    """Use case to activate or inactivate an existing medical service (RN-02)."""

    def __init__(
        self,
        service_repo: IServiceRepository,
        uow: Optional[IServiceUnitOfWork] = None,
    ) -> None:
        self.service_repo = service_repo
        self.uow = uow

    def execute(self, service_id: str, is_active: bool) -> ServicioMedico:
        """Logically update service availability without physical deletion.

        Raises:
            ServiceNotFoundError: If no service exists with the given ID.
        """
        service = self.service_repo.lock_by_id(service_id)
        if service is None:
            raise ServiceNotFoundError()

        service.cambiar_estado(is_active)
        _persist_service(self.service_repo, service, self.uow)
        return service


class UpdateServiceDetailsUseCase:
    def __init__(self, service_repo: IServiceRepository, uow: IServiceUnitOfWork) -> None:
        self.service_repo = service_repo
        self.uow = uow

    def execute(
        self, service_id: str, descripcion: Optional[str], requisitos: Optional[str],
    ) -> ServicioMedico:
        with self.uow:
            service = self.service_repo.lock_by_id(service_id)
            if service is None:
                raise ServiceNotFoundError()
            updated = replace(
                service,
                descripcion=service.descripcion if descripcion is None else descripcion,
                requisitos=service.requisitos if requisitos is None else requisitos,
            )
            self.service_repo.save(updated)
            self.uow.commit()
        return updated

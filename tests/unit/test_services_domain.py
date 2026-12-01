"""Unit tests for Medical Services domain entities and application use cases.

Tests run in complete isolation without database or FastAPI dependencies.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional

import pytest

from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.application.services_use_cases import (
    CreateServiceUseCase,
    ListServicesUseCase,
    UpdateServiceStatusUseCase,
)
from src.features.services.domain.exceptions import (
    DuplicateServiceError,
    ServiceNotFoundError,
    ServiceValidationError,
)
from src.features.services.domain.models import ServicioMedico
from src.features.services.domain.ports import IServiceRepository


class InMemoryServiceRepository(IServiceRepository):
    """In-memory repository double for isolated unit tests."""

    def __init__(self) -> None:
        self.services: Dict[str, ServicioMedico] = {}

    def save(self, service: ServicioMedico) -> None:
        self.services[service.id] = service

    def find_by_id(self, service_id: str) -> Optional[ServicioMedico]:
        return self.services.get(service_id)

    def find_by_name_insensitive(self, nombre: str) -> Optional[ServicioMedico]:
        for service in self.services.values():
            if service.matches_name(nombre):
                return service
        return None

    def list_all(self, active_only: bool = False) -> List[ServicioMedico]:
        items = list(self.services.values())
        if active_only:
            return [item for item in items if item.is_active]
        return items


class FakeServiceUnitOfWork(IServiceUnitOfWork):
    """Fake Unit of Work tracking commit and rollback calls."""

    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False

    def __enter__(self) -> IServiceUnitOfWork:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is not None:
            self.rollback()

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


class TestServicioMedicoDomain:
    """Pure unit tests for ServicioMedico entity."""

    def test_create_service_defaults_and_whitespace_normalization(self) -> None:
        service = ServicioMedico(
            nombre="  Pediatría  ",
            descripcion="  Atención médica infantil  ",
            requisitos="  Carnet de vacunación  ",
        )

        assert service.id
        assert service.nombre == "Pediatría"
        assert service.descripcion == "Atención médica infantil"
        assert service.requisitos == "Carnet de vacunación"
        assert service.is_active is True
        assert service.created_at.tzinfo == timezone.utc

    def test_inactivar_and_activar_preserve_entity_data(self) -> None:
        created = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        service = ServicioMedico(
            id="serv-123",
            nombre="Odontología",
            descripcion="Atención dental integral",
            requisitos="Cédula de identidad",
            created_at=created,
        )

        service.inactivar()
        assert service.is_active is False
        assert service.id == "serv-123"
        assert service.nombre == "Odontología"
        assert service.created_at == created

        service.activar()
        assert service.is_active is True

        service.cambiar_estado(False)
        assert service.is_active is False

    @pytest.mark.parametrize(
        "kwargs,expected_field",
        [
            (
                {
                    "id": "   ",
                    "nombre": "Cardiología",
                    "descripcion": "Especialidad del corazón",
                    "requisitos": "Orden médica",
                },
                "id",
            ),
            (
                {
                    "id": "serv-1",
                    "nombre": "   ",
                    "descripcion": "Especialidad del corazón",
                    "requisitos": "Orden médica",
                },
                "nombre",
            ),
            (
                {
                    "id": "serv-1",
                    "nombre": "Cardiología",
                    "descripcion": "",
                    "requisitos": "Orden médica",
                },
                "descripcion",
            ),
            (
                {
                    "id": "serv-1",
                    "nombre": "Cardiología",
                    "descripcion": "Especialidad del corazón",
                    "requisitos": "  ",
                },
                "requisitos",
            ),
        ],
    )
    def test_blank_required_fields_raise_validation_error(
        self, kwargs: dict, expected_field: str
    ) -> None:
        with pytest.raises(ServiceValidationError) as exc_info:
            ServicioMedico(**kwargs)

        assert exc_info.value.field == expected_field


class TestServicesUseCases:
    """Isolated unit tests for Create, List, and UpdateStatus use cases."""

    def test_create_service_success(self) -> None:
        repo = InMemoryServiceRepository()
        uow = FakeServiceUnitOfWork()
        use_case = CreateServiceUseCase(service_repo=repo, uow=uow)

        created = use_case.execute(
            nombre="Pediatría",
            descripcion="Atención médica infantil",
            requisitos="Carnet de vacunación",
        )

        assert created.nombre == "Pediatría"
        assert created.is_active is True
        assert uow.committed is True
        assert repo.find_by_id(created.id) is created

    def test_create_service_rejects_case_insensitive_duplicate(self) -> None:
        repo = InMemoryServiceRepository()
        repo.save(
            ServicioMedico(
                id="serv-1",
                nombre="Pediatría",
                descripcion="Atención médica infantil",
                requisitos="Carnet de vacunación",
            )
        )
        uow = FakeServiceUnitOfWork()
        use_case = CreateServiceUseCase(service_repo=repo, uow=uow)

        with pytest.raises(DuplicateServiceError) as exc_info:
            use_case.execute(
                nombre="  pediatría ",
                descripcion="Otra descripción",
                requisitos="Otros requisitos",
            )

        assert str(exc_info.value) == "El servicio ya se encuentra registrado"
        assert uow.committed is False
        assert len(repo.list_all()) == 1

    def test_list_services_active_filter(self) -> None:
        repo = InMemoryServiceRepository()
        repo.save(
            ServicioMedico(
                id="s1",
                nombre="Pediatría",
                descripcion="Atención infantil",
                requisitos="Carnet",
                is_active=True,
            )
        )
        repo.save(
            ServicioMedico(
                id="s2",
                nombre="Cardiología",
                descripcion="Atención cardiovascular",
                requisitos="Electrocardiograma",
                is_active=True,
            )
        )
        repo.save(
            ServicioMedico(
                id="s3",
                nombre="Dermatología",
                descripcion="Atención de piel",
                requisitos="Cédula",
                is_active=False,
            )
        )

        use_case = ListServicesUseCase(service_repo=repo)

        all_services = use_case.execute(active_only=False)
        active_services = use_case.execute(active_only=True)

        assert len(all_services) == 3
        assert [s.nombre for s in active_services] == ["Pediatría", "Cardiología"]

    def test_update_service_status_logical_inactivation_rn02(self) -> None:
        repo = InMemoryServiceRepository()
        uow = FakeServiceUnitOfWork()
        repo.save(
            ServicioMedico(
                id="serv-123",
                nombre="Odontología",
                descripcion="Atención dental",
                requisitos="Cédula",
                is_active=True,
            )
        )
        use_case = UpdateServiceStatusUseCase(service_repo=repo, uow=uow)

        updated = use_case.execute(service_id="serv-123", is_active=False)

        assert updated.is_active is False
        assert uow.committed is True
        # RN-02: entity remains persisted in repository (no hard deletion)
        persisted = repo.find_by_id("serv-123")
        assert persisted is not None
        assert persisted.is_active is False

    def test_update_service_status_not_found(self) -> None:
        repo = InMemoryServiceRepository()
        use_case = UpdateServiceStatusUseCase(service_repo=repo)

        with pytest.raises(ServiceNotFoundError) as exc_info:
            use_case.execute(service_id="missing-id", is_active=False)

        assert str(exc_info.value) == "Servicio medico no encontrado"

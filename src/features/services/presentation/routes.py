#src/features/services/presentation/routes.py
"""FastAPI router for Medical Services and Specialties (/api/v1/services)."""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from src.core.database import get_session
from src.core.security import get_current_user, require_admin
from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.application.services_use_cases import (
    CreateServiceUseCase,
    ListServicesUseCase,
    UpdateServiceDetailsUseCase,
    UpdateServiceStatusUseCase,
)
from src.features.services.data.repositories import (
    SqlAlchemyServiceRepository,
    SqlAlchemyServiceUnitOfWork,
)
from src.features.services.domain.exceptions import (
    DuplicateServiceError,
    ServiceNotFoundError,
    ServiceValidationError,
)
from src.features.services.domain.models import ServicioMedico
from src.features.services.domain.ports import IServiceRepository
from src.features.users.data.repositories import SqlAlchemyUserRepository
from src.features.users.domain.models import User

services_router = APIRouter()


class CreateServiceRequest(BaseModel):
    """Schema for creating a new medical service or specialty."""

    model_config = ConfigDict(str_strip_whitespace=True)

    nombre: str = Field(..., min_length=3, max_length=100)
    descripcion: str = Field(..., min_length=5, max_length=500)
    requisitos: str = Field(..., min_length=3, max_length=500)


class UpdateServiceDetailsRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    descripcion: Optional[str] = Field(default=None, min_length=5, max_length=500)
    requisitos: Optional[str] = Field(default=None, min_length=3, max_length=500)


class UpdateServiceStatusRequest(BaseModel):
    """Schema for activating or inactivating a medical service."""

    is_active: bool


class ServiceResponse(BaseModel):
    """Schema representing a medical service in API responses."""

    id: str
    nombre: str
    descripcion: str
    requisitos: str
    is_active: bool
    created_at: datetime

    @classmethod
    def from_domain(cls, service: ServicioMedico) -> ServiceResponse:
        """Map a ServicioMedico domain entity to an API response schema."""
        return cls(
            id=service.id,
            nombre=service.nombre,
            descripcion=service.descripcion,
            requisitos=service.requisitos,
            is_active=service.is_active,
            created_at=service.created_at,
        )


class ServiceDoctorResponse(BaseModel):
    """Public doctor summary for booking a medical token under a specialty."""

    id: str
    full_name: str
    especialidad_id: Optional[str] = None
    is_active: bool


# Dependency Providers
def get_service_repository(
    session: Session = Depends(get_session),
) -> IServiceRepository:
    """Provide the SQLAlchemy-backed medical service repository."""
    return SqlAlchemyServiceRepository(session)


def get_service_unit_of_work(
    session: Session = Depends(get_session),
) -> IServiceUnitOfWork:
    """Provide the SQLAlchemy Unit of Work for medical service writes."""
    return SqlAlchemyServiceUnitOfWork(session)


def get_create_service_use_case(
    service_repo: IServiceRepository = Depends(get_service_repository),
    uow: IServiceUnitOfWork = Depends(get_service_unit_of_work),
) -> CreateServiceUseCase:
    return CreateServiceUseCase(service_repo=service_repo, uow=uow)


def get_list_services_use_case(
    service_repo: IServiceRepository = Depends(get_service_repository),
) -> ListServicesUseCase:
    return ListServicesUseCase(service_repo=service_repo)


def get_update_service_status_use_case(
    service_repo: IServiceRepository = Depends(get_service_repository),
    uow: IServiceUnitOfWork = Depends(get_service_unit_of_work),
) -> UpdateServiceStatusUseCase:
    return UpdateServiceStatusUseCase(service_repo=service_repo, uow=uow)


def get_user_repository(
    session: Session = Depends(get_session),
) -> SqlAlchemyUserRepository:
    """Provide the SQLAlchemy-backed user repository."""
    return SqlAlchemyUserRepository(session)


@services_router.get(
    "",
    response_model=List[ServiceResponse],
    status_code=status.HTTP_200_OK,
)
def list_services(
    active_only: bool = Query(default=False),
    _current_user: User = Depends(get_current_user),
    use_case: ListServicesUseCase = Depends(get_list_services_use_case),
) -> List[ServiceResponse]:
    """List medical services for authenticated mobile and web clients."""
    services = use_case.execute(active_only=active_only)
    return [ServiceResponse.from_domain(service) for service in services]


@services_router.get(
    "/{service_id}/doctors",
    response_model=List[ServiceDoctorResponse],
    status_code=status.HTTP_200_OK,
)
def list_service_doctors(
    service_id: str,
    _current_user: User = Depends(get_current_user),
    user_repo: SqlAlchemyUserRepository = Depends(get_user_repository),
) -> List[ServiceDoctorResponse]:
    """List active doctors for a given service/specialty ID."""
    doctors = user_repo.list_doctors_by_specialty(
        specialty_id=service_id,
        is_active=True,
    )
    return [
        ServiceDoctorResponse(
            id=str(doc.id),
            full_name=(doc.full_name or "").strip() or "Doctor",
            especialidad_id=str(doc.especialidad_id) if doc.especialidad_id else None,
            is_active=bool(doc.is_active),
        )
        for doc in doctors
    ]


@services_router.post(
    "",
    response_model=ServiceResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_service(
    request: CreateServiceRequest,
    _admin: User = Depends(require_admin),
    use_case: CreateServiceUseCase = Depends(get_create_service_use_case),
) -> ServiceResponse:
    """Create a new medical service (admin role only)."""
    try:
        service = use_case.execute(
            nombre=request.nombre,
            descripcion=request.descripcion,
            requisitos=request.requisitos,
        )
        return ServiceResponse.from_domain(service)
    except DuplicateServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )
    except ServiceValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        )


@services_router.patch(
    "/{service_id}/status",
    response_model=ServiceResponse,
    status_code=status.HTTP_200_OK,
)
def update_service_status(
    service_id: str,
    request: UpdateServiceStatusRequest,
    _admin: User = Depends(require_admin),
    use_case: UpdateServiceStatusUseCase = Depends(get_update_service_status_use_case),
) -> ServiceResponse:
    """Activate or logically inactivate a medical service (admin role only, RN-02)."""
    try:
        service = use_case.execute(
            service_id=service_id,
            is_active=request.is_active,
        )
        return ServiceResponse.from_domain(service)
    except ServiceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        )

@services_router.patch("/{service_id}", response_model=ServiceResponse)
def update_service_details(
    service_id: str,
    request: UpdateServiceDetailsRequest,
    _admin: User = Depends(require_admin),
    service_repo: IServiceRepository = Depends(get_service_repository),
    uow: IServiceUnitOfWork = Depends(get_service_unit_of_work),
) -> ServiceResponse:
    if request.descripcion is None and request.requisitos is None:
        raise HTTPException(status_code=422, detail="Indique descripcion o requisitos")
    try:
        service = UpdateServiceDetailsUseCase(service_repo, uow).execute(
            service_id, request.descripcion, request.requisitos,
        )
    except ServiceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ServiceValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ServiceResponse.from_domain(service)

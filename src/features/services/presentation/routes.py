"""FastAPI router for Medical Services and Specialties (/api/v1/services)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from src.core.database import get_session
from src.features.services.application.ports import IServiceUnitOfWork
from src.features.services.application.services_use_cases import (
    CreateServiceUseCase,
    ListServicesUseCase,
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
from src.features.users.application.exceptions import InvalidTokenException
from src.features.users.application.ports import ITokenService
from src.features.users.domain.models import User
from src.features.users.domain.ports import IUserRepository
from src.features.users.presentation.routes import (
    get_token_service,
    get_user_repository,
)

services_router = APIRouter()
bearer_scheme = HTTPBearer(auto_error=False)


class CreateServiceRequest(BaseModel):
    """Schema for creating a new medical service or specialty."""

    model_config = ConfigDict(str_strip_whitespace=True)

    nombre: str = Field(..., min_length=3, max_length=100)
    descripcion: str = Field(..., min_length=5, max_length=500)
    requisitos: str = Field(..., min_length=3, max_length=500)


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
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token",
        )
    return user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    """Enforce that the authenticated user holds the 'admin' role."""
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient privileges: admin role required",
        )
    return current_user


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

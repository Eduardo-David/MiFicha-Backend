"""FastAPI router for Hospital Staff User Management (/api/v1/admin/users)."""

from __future__ import annotations

import os
import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlmodel import Session

from src.core.database import get_session
from src.core.security import require_roles
from src.features.services.domain.ports import IScheduleRepository, IServiceRepository
from src.features.services.presentation.routes import get_service_repository
from src.features.services.presentation.schedules_routes import get_schedule_repository
from src.features.users.application.manage_staff_use_cases import (
    CreateStaffAccountUseCase,
    ListStaffAccountsUseCase,
    ResendStaffCredentialsUseCase,
    UpdateDoctorAssignmentUseCase,
    UpdateStaffStatusUseCase,
)
from src.features.users.application.ports import IUnitOfWork
from src.features.users.data.email_notifier import MockEmailService
from src.features.users.data.smtp_email_service import SmtpEmailService
from src.features.users.data.repositories import SqlAlchemyUserRepository
from src.features.users.domain.exceptions import (
    CorreoDuplicadoError,
    EspecialidadRequeridaError,
    StaffNotFoundError,
    ValidationError,
)
from src.features.users.domain.models import RolPersonal, User
from src.features.users.domain.ports import (
    IEmailService,
    IPasswordHasher,
    IStaffRepository,
    IUserRepository,
)
from src.features.users.presentation.routes import (
    get_password_hasher,
    get_unit_of_work,
    get_user_repository,
)

admin_users_router = APIRouter()
require_staff_admin = require_roles(
    "admin",
    detail="No tiene privilegios de Administrador para gestionar personal",
)


class StaffCreateRequest(BaseModel):
    """Schema for creating a hospital doctor or administrator account."""

    model_config = ConfigDict(str_strip_whitespace=True)

    full_name: str = Field(..., min_length=2, max_length=150)
    email: EmailStr
    role: RolPersonal
    especialidad_id: Optional[uuid.UUID] = None
    consultorio: str = Field(default="Por definir", max_length=64)


class StaffCreateResponse(BaseModel):
    """Schema returned upon staff account creation."""

    message: str = "Cuenta de personal creada exitosamente."
    user_id: uuid.UUID
    full_name: Optional[str] = None
    email: str
    role: str
    especialidad_id: Optional[str] = None
    consultorio: Optional[str] = None
    must_change_password: bool
    email_status: str


class StaffUserResponse(BaseModel):
    """Schema representing a staff member in admin listings."""

    user_id: uuid.UUID
    full_name: Optional[str] = None
    email: str
    role: str
    especialidad_id: Optional[str] = None
    is_active: bool
    must_change_password: bool
    email_status: Optional[str] = None
    consultorio: Optional[str] = None

    @classmethod
    def from_domain(cls, user: User) -> StaffUserResponse:
        return cls(
            user_id=user.id,
            full_name=user.full_name,
            email=user.email,
            role=user.role,
            especialidad_id=user.especialidad_id,
            is_active=user.is_active,
            must_change_password=user.must_change_password,
            email_status=user.email_status,
            consultorio=user.consultorio,
        )


class UpdateStaffStatusRequest(BaseModel):
    """Schema for activating or inactivating a staff account."""

    is_active: bool


class UpdateStaffStatusResponse(BaseModel):
    """Schema returned after updating staff account status."""

    message: str = "Estado de la cuenta actualizado exitosamente."
    user_id: uuid.UUID
    is_active: bool


class ResendEmailResponse(BaseModel):
    """Schema returned after re-attempting credential email dispatch."""

    message: str = "Correo con credenciales reenviado exitosamente."
    user_id: uuid.UUID
    email_status: str


# Dependency Providers
def get_staff_repository(
    session: Session = Depends(get_session),
) -> IStaffRepository:
    """Provide the SQLAlchemy-backed staff query repository."""
    return SqlAlchemyUserRepository(session)


def get_email_service() -> IEmailService:
    """Provide the credential email delivery adapter.

    Intenta usar SMTP si están configuradas las credenciales en el entorno;
    de lo contrario, cae back a MockEmailService para desarrollo y pruebas.
    """
    smtp_host = os.getenv("SMTP_HOST")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER", "")
    smtp_password = os.getenv("SMTP_PASSWORD", "")
    use_tls = os.getenv("EMAIL_USE_TLS", "true").lower() == "true"

    if smtp_host and smtp_user:
        return SmtpEmailService(
            smtp_host=smtp_host,
            smtp_port=smtp_port,
            smtp_user=smtp_user,
            smtp_password=smtp_password,
            use_tls=use_tls,
        )

    # Fallback a MockEmailService (con should_succeed=True por defecto)
    return MockEmailService()


def get_create_staff_use_case(
    uow: IUnitOfWork = Depends(get_unit_of_work),
    user_repo: IUserRepository = Depends(get_user_repository),
    service_repo: IServiceRepository = Depends(get_service_repository),
    password_hasher: IPasswordHasher = Depends(get_password_hasher),
    email_service: IEmailService = Depends(get_email_service),
) -> CreateStaffAccountUseCase:
    return CreateStaffAccountUseCase(
        uow=uow,
        user_repo=user_repo,
        service_repo=service_repo,
        password_hasher=password_hasher,
        email_service=email_service,
    )


def get_list_staff_use_case(
    staff_repo: IStaffRepository = Depends(get_staff_repository),
) -> ListStaffAccountsUseCase:
    return ListStaffAccountsUseCase(staff_repo=staff_repo)


def get_update_staff_status_use_case(
    uow: IUnitOfWork = Depends(get_unit_of_work),
    user_repo: IUserRepository = Depends(get_user_repository),
) -> UpdateStaffStatusUseCase:
    return UpdateStaffStatusUseCase(uow=uow, user_repo=user_repo)


def get_resend_credentials_use_case(
    uow: IUnitOfWork = Depends(get_unit_of_work),
    user_repo: IUserRepository = Depends(get_user_repository),
    password_hasher: IPasswordHasher = Depends(get_password_hasher),
    email_service: IEmailService = Depends(get_email_service),
) -> ResendStaffCredentialsUseCase:
    return ResendStaffCredentialsUseCase(
        uow=uow,
        user_repo=user_repo,
        password_hasher=password_hasher,
        email_service=email_service,
    )


@admin_users_router.post(
    "",
    response_model=StaffCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_staff_user(
    request: StaffCreateRequest,
    _admin: User = Depends(require_staff_admin),
    use_case: CreateStaffAccountUseCase = Depends(get_create_staff_use_case),
) -> StaffCreateResponse:
    """Register a new doctor or admin user and dispatch temporary credentials."""
    try:
        user = use_case.execute(
            full_name=request.full_name,
            email=str(request.email),
            role=request.role.value,
            especialidad_id=(
                str(request.especialidad_id)
                if request.especialidad_id is not None
                else None
            ),
            consultorio=request.consultorio,
        )
        return StaffCreateResponse(
            user_id=user.id,
            full_name=user.full_name,
            email=user.email,
            role=user.role,
            especialidad_id=user.especialidad_id,
            consultorio=user.consultorio,
            must_change_password=user.must_change_password,
            email_status=user.email_status or "PENDING_RETRY",
        )
    except CorreoDuplicadoError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )
    except (EspecialidadRequeridaError, ValidationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        )


@admin_users_router.get(
    "",
    response_model=List[StaffUserResponse],
    status_code=status.HTTP_200_OK,
)
def list_staff_users(
    role: Optional[RolPersonal] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    _admin: User = Depends(require_staff_admin),
    use_case: ListStaffAccountsUseCase = Depends(get_list_staff_use_case),
) -> List[StaffUserResponse]:
    """List hospital staff accounts with optional role and active status filters."""
    users = use_case.execute(
        role=role.value if role is not None else None,
        is_active=is_active,
    )
    return [StaffUserResponse.from_domain(user) for user in users]


@admin_users_router.patch(
    "/{user_id}/status",
    response_model=UpdateStaffStatusResponse,
    status_code=status.HTTP_200_OK,
)
def update_staff_status(
    user_id: uuid.UUID,
    request: UpdateStaffStatusRequest,
    _admin: User = Depends(require_staff_admin),
    use_case: UpdateStaffStatusUseCase = Depends(get_update_staff_status_use_case),
) -> UpdateStaffStatusResponse:
    """Activate or logically inactivate a hospital staff account."""
    try:
        user = use_case.execute(user_id=user_id, is_active=request.is_active)
        return UpdateStaffStatusResponse(
            user_id=user.id,
            is_active=user.is_active,
        )
    except StaffNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        )


@admin_users_router.post(
    "/{user_id}/resend-email",
    response_model=ResendEmailResponse,
    status_code=status.HTTP_200_OK,
)
def resend_staff_credentials_email(
    user_id: uuid.UUID,
    _admin: User = Depends(require_staff_admin),
    use_case: ResendStaffCredentialsUseCase = Depends(get_resend_credentials_use_case),
) -> ResendEmailResponse:
    """Re-generate temporary credentials and retry email delivery for a staff user."""
    try:
        user = use_case.execute(user_id=user_id)
        return ResendEmailResponse(
            user_id=user.id,
            email_status=user.email_status or "PENDING_RETRY",
        )
    except StaffNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        )


class UpdateDoctorAssignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    especialidad_id: Optional[uuid.UUID] = None
    consultorio: Optional[str] = Field(default=None, min_length=1, max_length=64)


def get_update_doctor_assignment_use_case(
    uow: IUnitOfWork = Depends(get_unit_of_work),
    user_repo: IUserRepository = Depends(get_user_repository),
    service_repo: IServiceRepository = Depends(get_service_repository),
    schedule_repo: IScheduleRepository = Depends(get_schedule_repository),
) -> UpdateDoctorAssignmentUseCase:
    return UpdateDoctorAssignmentUseCase(uow, user_repo, service_repo, schedule_repo)


@admin_users_router.patch("/{user_id}/assignment", response_model=StaffUserResponse)
def update_doctor_assignment(
    user_id: uuid.UUID,
    request: UpdateDoctorAssignmentRequest,
    _admin: User = Depends(require_staff_admin),
    use_case: UpdateDoctorAssignmentUseCase = Depends(get_update_doctor_assignment_use_case),
) -> StaffUserResponse:
    if request.especialidad_id is None and request.consultorio is None:
        raise HTTPException(status_code=422, detail="Indique la especialidad o el consultorio")
    try:
        doctor = use_case.execute(
            user_id,
            str(request.especialidad_id) if request.especialidad_id is not None else None,
            request.consultorio,
        )
    except StaffNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except EspecialidadRequeridaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return StaffUserResponse.from_domain(doctor)

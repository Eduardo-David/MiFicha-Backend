"""Profile and account security endpoints used by the hospital staff panel."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, EmailStr, SecretStr, StringConstraints
from sqlalchemy.exc import IntegrityError

from src.core.security import require_roles
from src.features.users.application.exceptions import EntityAlreadyExistsException, InvalidCredentialsException
from src.features.users.application.get_profile_use_case import GetProfileUseCase
from src.features.users.application.ports import IUnitOfWork
from src.features.users.application.staff_profile_use_cases import (
    ChangeStaffPasswordUseCase,
    UpdateStaffProfileUseCase,
)
from src.features.users.domain.exceptions import ValidationError
from src.features.users.domain.models import User
from src.features.users.domain.ports import IPersonaRepository, IPasswordHasher, IUserRepository
from src.features.users.presentation.routes import (
    UserProfileResponse,
    get_get_profile_use_case,
    get_password_hasher,
    get_persona_repository,
    get_unit_of_work,
    get_user_repository,
)

staff_profile_router = APIRouter()
require_staff_profile = require_roles("doctor", "admin")


class StaffProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=150)] | None = None
    email: EmailStr | None = None
    identity_card: Annotated[str, StringConstraints(strip_whitespace=True, min_length=5)] | None = None
    phone: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[67][0-9]{7}$")] | None = None
    consultorio: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    current_password: SecretStr | None = None


class ChangePasswordRequest(BaseModel):
    current_password: SecretStr
    new_password: SecretStr
    confirm_password: SecretStr | None = None


class ChangePasswordResponse(BaseModel):
    message: str = "Contraseña actualizada exitosamente"
    must_change_password: bool = False


def get_update_staff_profile_use_case(
    uow: IUnitOfWork = Depends(get_unit_of_work),
    user_repo: IUserRepository = Depends(get_user_repository),
    persona_repo: IPersonaRepository = Depends(get_persona_repository),
    password_hasher: IPasswordHasher = Depends(get_password_hasher),
) -> UpdateStaffProfileUseCase:
    return UpdateStaffProfileUseCase(uow, user_repo, persona_repo, password_hasher)


def get_change_staff_password_use_case(
    uow: IUnitOfWork = Depends(get_unit_of_work),
    user_repo: IUserRepository = Depends(get_user_repository),
    password_hasher: IPasswordHasher = Depends(get_password_hasher),
) -> ChangeStaffPasswordUseCase:
    return ChangeStaffPasswordUseCase(uow, user_repo, password_hasher)


@staff_profile_router.get("/auth/me", response_model=UserProfileResponse)
def get_staff_profile(
    staff: User = Depends(require_staff_profile),
    profile: GetProfileUseCase = Depends(get_get_profile_use_case),
) -> UserProfileResponse:
    try:
        return UserProfileResponse(**profile.execute(staff.id))
    except InvalidCredentialsException as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


@staff_profile_router.put("/users/me", response_model=UserProfileResponse)
def update_staff_profile(
    request: StaffProfileUpdateRequest,
    staff: User = Depends(require_staff_profile),
    update: UpdateStaffProfileUseCase = Depends(get_update_staff_profile_use_case),
    profile: GetProfileUseCase = Depends(get_get_profile_use_case),
) -> UserProfileResponse:
    try:
        update.execute(
            staff.id,
            full_name=request.full_name,
            email=request.email,
            identity_card=request.identity_card,
            phone=request.phone,
            consultorio=request.consultorio,
            update_consultorio="consultorio" in request.model_fields_set,
            current_password=request.current_password.get_secret_value() if request.current_password else None,
        )
    except InvalidCredentialsException as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except EntityAlreadyExistsException as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        if getattr(exc.orig, "pgcode", None) == "23505":
            raise HTTPException(status_code=409, detail="El correo o la cédula ya están registrados") from exc
        raise
    return get_staff_profile(staff, profile)


@staff_profile_router.post("/auth/change-password", response_model=ChangePasswordResponse)
def change_staff_password(
    request: ChangePasswordRequest,
    user: User = Depends(require_roles("doctor", "admin", "patient")),
    change: ChangeStaffPasswordUseCase = Depends(get_change_staff_password_use_case),
) -> ChangePasswordResponse:
    try:
        change.execute(
            user.id,
            request.current_password.get_secret_value(),
            request.new_password.get_secret_value(),
            request.confirm_password.get_secret_value() if request.confirm_password else None,
        )
    except InvalidCredentialsException as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ChangePasswordResponse()

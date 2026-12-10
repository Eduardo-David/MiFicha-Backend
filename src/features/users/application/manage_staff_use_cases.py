"""Application use cases for Hospital Staff User Management (CU-11 / B-010)."""

from __future__ import annotations

import secrets
import string
import uuid
from dataclasses import replace
from typing import List, Optional

from src.features.services.domain.ports import IScheduleRepository, IServiceRepository
from src.features.users.application.ports import IUnitOfWork
from src.features.users.domain.exceptions import (
    CorreoDuplicadoError,
    EspecialidadRequeridaError,
    StaffNotFoundError,
)
from src.features.users.domain.models import (
    EmailStatus,
    RolPersonal,
    User,
    UsuarioPersonal,
)
from src.features.users.domain.ports import (
    IEmailService,
    IPasswordHasher,
    IStaffRepository,
    IUserRepository,
)

_SPECIAL_CHARS = "!@#$%^&*()-_=+"
_ALL_PASSWORD_CHARS = (
    string.ascii_uppercase + string.ascii_lowercase + string.digits + _SPECIAL_CHARS
)


def generate_temp_password(length: int = 12) -> str:
    """Generate a cryptographically secure temporary password meeting complexity rules."""
    if length < 12:
        raise ValueError("Temporary password length must be at least 12 characters")

    chars = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
        secrets.choice(_SPECIAL_CHARS),
    ]
    chars.extend(secrets.choice(_ALL_PASSWORD_CHARS) for _ in range(length - 4))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _dispatch_credentials_resiliently(
    user: User,
    temp_password: str,
    email_service: IEmailService,
    user_repo: IUserRepository,
    uow: IUnitOfWork,
) -> None:
    """Attempt credential email delivery without rolling back persisted user creation."""
    try:
        sent = email_service.send_credentials_email(
            email=user.email,
            temp_password=temp_password,
            user_name=user.full_name or user.email,
        )
    except Exception:
        sent = False

    if sent:
        user.mark_email_sent()
        with uow:
            user_repo.save(user)
            uow.commit()


class CreateStaffAccountUseCase:
    """Create a doctor or admin account with temporary password and email dispatch."""

    def __init__(
        self,
        uow: IUnitOfWork,
        user_repo: IUserRepository,
        service_repo: IServiceRepository,
        password_hasher: IPasswordHasher,
        email_service: IEmailService,
    ) -> None:
        self.uow = uow
        self.user_repo = user_repo
        self.service_repo = service_repo
        self.password_hasher = password_hasher
        self.email_service = email_service

    def execute(
        self,
        full_name: str,
        email: str,
        role: str,
        especialidad_id: Optional[str] = None,
        consultorio: str = "Por definir",
    ) -> User:
        """Create and persist a staff account, then attempt resilient email dispatch."""
        normalized_email = email.strip()
        if self.user_repo.find_by_email(normalized_email) is not None:
            raise CorreoDuplicadoError()

        if role == RolPersonal.DOCTOR.value:
            if not especialidad_id:
                raise EspecialidadRequeridaError()
            service = self.service_repo.find_by_id(str(especialidad_id))
            if service is None or not service.is_active:
                raise EspecialidadRequeridaError()

        temp_password = generate_temp_password(12)
        password_hash = self.password_hasher.hash(temp_password)

        staff_entity = UsuarioPersonal(
            full_name=full_name,
            email=normalized_email,
            role=role,
            password_hash=password_hash,
            especialidad_id=str(especialidad_id) if especialidad_id is not None else None,
            consultorio=consultorio,
        )
        user = staff_entity.to_user()
        user.mark_email_pending_retry()

        with self.uow:
            self.user_repo.save(user)
            self.uow.commit()

        _dispatch_credentials_resiliently(
            user=user,
            temp_password=temp_password,
            email_service=self.email_service,
            user_repo=self.user_repo,
            uow=self.uow,
        )
        return user


class ListStaffAccountsUseCase:
    """List hospital staff accounts with optional role and status filtering."""

    def __init__(self, staff_repo: IStaffRepository) -> None:
        self.staff_repo = staff_repo

    def execute(
        self,
        role: Optional[str] = None,
        is_active: Optional[bool] = None,
    ) -> List[User]:
        """Return staff users matching optional filters."""
        return self.staff_repo.list_staff(role=role, is_active=is_active)


class UpdateStaffStatusUseCase:
    """Logically activate or inactivate a staff account without physical deletion."""

    def __init__(self, uow: IUnitOfWork, user_repo: IUserRepository) -> None:
        self.uow = uow
        self.user_repo = user_repo

    def execute(self, user_id: uuid.UUID, is_active: bool) -> User:
        """Toggle logical active flag for a doctor or admin account."""
        user = self.user_repo.find_by_id(user_id)
        if user is None or user.role not in {
            RolPersonal.DOCTOR.value,
            RolPersonal.ADMIN.value,
        }:
            raise StaffNotFoundError()

        user.cambiar_estado(is_active)
        with self.uow:
            self.user_repo.save(user)
            self.uow.commit()
        return user


class ResendStaffCredentialsUseCase:
    """Re-issue temporary credentials and dispatch email for a staff account."""

    def __init__(
        self,
        uow: IUnitOfWork,
        user_repo: IUserRepository,
        password_hasher: IPasswordHasher,
        email_service: IEmailService,
    ) -> None:
        self.uow = uow
        self.user_repo = user_repo
        self.password_hasher = password_hasher
        self.email_service = email_service

    def execute(self, user_id: uuid.UUID) -> User:
        """Generate a fresh temporary password and re-attempt credential email delivery."""
        user = self.user_repo.find_by_id(user_id)
        if user is None or user.role not in {
            RolPersonal.DOCTOR.value,
            RolPersonal.ADMIN.value,
        }:
            raise StaffNotFoundError()

        temp_password = generate_temp_password(12)
        user.password_hash = self.password_hasher.hash(temp_password)
        user.must_change_password = True
        user.email_status = EmailStatus.PENDING_RETRY.value

        with self.uow:
            self.user_repo.save(user)
            self.uow.commit()

        _dispatch_credentials_resiliently(
            user=user,
            temp_password=temp_password,
            email_service=self.email_service,
            user_repo=self.user_repo,
            uow=self.uow,
        )
        return user


class UpdateDoctorAssignmentUseCase:
    """Update an assignment and keep its recurring schedule blocks associated."""

    def __init__(
        self, uow: IUnitOfWork, user_repo: IUserRepository, service_repo: IServiceRepository,
        schedule_repo: IScheduleRepository,
    ) -> None:
        self.uow = uow
        self.user_repo = user_repo
        self.service_repo = service_repo
        self.schedule_repo = schedule_repo

    def execute(
        self, doctor_id: uuid.UUID, especialidad_id: Optional[str], consultorio: Optional[str],
    ) -> User:
        with self.uow:
            doctor = self.user_repo.lock_by_id(doctor_id)
            if doctor is None or doctor.role != RolPersonal.DOCTOR.value:
                raise StaffNotFoundError()

            if especialidad_id is not None and especialidad_id != doctor.especialidad_id:
                service = self.service_repo.find_by_id(especialidad_id)
                if service is None or not service.is_active:
                    raise EspecialidadRequeridaError()
                blocks = self.schedule_repo.get_by_doctor(doctor_id)
                self.schedule_repo.save_many([
                    replace(block, service_id=especialidad_id)
                    for block in blocks if block.service_id != especialidad_id
                ])
                doctor.especialidad_id = especialidad_id
            if consultorio is not None:
                doctor.consultorio = consultorio
            self.user_repo.save(doctor)
            self.uow.commit()
        return doctor

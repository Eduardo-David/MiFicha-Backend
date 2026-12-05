"""Unit tests for Hospital Staff domain invariants and use cases (CU-11 / B-010)."""

from __future__ import annotations

import string
import uuid
from typing import Dict, List, Optional

import pytest

from src.features.services.domain.models import ServicioMedico
from src.features.services.domain.ports import IServiceRepository
from src.features.users.application.manage_staff_use_cases import (
    CreateStaffAccountUseCase,
    ListStaffAccountsUseCase,
    ResendStaffCredentialsUseCase,
    UpdateStaffStatusUseCase,
    generate_temp_password,
)
from src.features.users.application.ports import IUnitOfWork
from src.features.users.data.auth.bcrypt_hasher import BcryptPasswordHasher
from src.features.users.data.email_notifier import MockEmailService
from src.features.users.domain.exceptions import (
    CorreoDuplicadoError,
    EspecialidadRequeridaError,
    StaffNotFoundError,
    ValidationError,
)
from src.features.users.domain.models import User, UsuarioPersonal
from src.features.users.domain.ports import IEmailService, IStaffRepository, IUserRepository


class InMemoryUserStaffRepository(IUserRepository, IStaffRepository):
    def __init__(self) -> None:
        self.users: Dict[uuid.UUID, User] = {}

    def save(self, user: User) -> None:
        self.users[user.id] = user

    def find_by_id(self, user_id: uuid.UUID) -> Optional[User]:
        return self.users.get(user_id)

    def find_by_email(self, email: str) -> Optional[User]:
        for user in self.users.values():
            if user.email == email:
                return user
        return None

    def delete(self, user_id: uuid.UUID) -> None:
        self.users.pop(user_id, None)

    def list_staff(
        self,
        role: Optional[str] = None,
        is_active: Optional[bool] = None,
    ) -> List[User]:
        items = [u for u in self.users.values() if u.role in {"doctor", "admin"}]
        if role is not None:
            items = [u for u in items if u.role == role]
        if is_active is not None:
            items = [u for u in items if u.is_active is is_active]
        return items


class InMemoryServiceRepository(IServiceRepository):
    def __init__(self) -> None:
        self.services: Dict[str, ServicioMedico] = {}

    def save(self, service: ServicioMedico) -> None:
        self.services[service.id] = service

    def find_by_id(self, service_id: str) -> Optional[ServicioMedico]:
        return self.services.get(service_id)

    def find_by_name_insensitive(self, nombre: str) -> Optional[ServicioMedico]:
        return None

    def list_all(self, active_only: bool = False) -> List[ServicioMedico]:
        return list(self.services.values())


class FakeUnitOfWork(IUnitOfWork):
    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0

    def __enter__(self) -> IUnitOfWork:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is not None:
            self.rollback()

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


class ExplodingEmailService(IEmailService):
    def send_credentials_email(self, email: str, temp_password: str, user_name: str) -> bool:
        raise RuntimeError("SMTP server unavailable")


class CapturingEmailService(IEmailService):
    def __init__(self) -> None:
        self.last_password: Optional[str] = None

    def send_credentials_email(self, email: str, temp_password: str, user_name: str) -> bool:
        self.last_password = temp_password
        return True


def test_generate_temp_password_complexity() -> None:
    password = generate_temp_password(12)
    assert len(password) == 12
    assert any(c.isupper() for c in password)
    assert any(c.islower() for c in password)
    assert any(c.isdigit() for c in password)
    assert any(c in "!@#$%^&*()-_=+" for c in password)
    assert len(set(password)) > 1
    assert not any(c in string.whitespace for c in password)


def test_usuario_personal_invariants() -> None:
    with pytest.raises(EspecialidadRequeridaError):
        UsuarioPersonal(
            full_name="Dr. Ana Ruiz",
            email="ana.ruiz@mificha.com",
            role="doctor",
            password_hash="hashed",
            especialidad_id=None,
        )

    with pytest.raises(ValidationError):
        UsuarioPersonal(
            full_name="Admin Uno",
            email="admin1@mificha.com",
            role="admin",
            password_hash="hashed",
            especialidad_id=str(uuid.uuid4()),
        )

    with pytest.raises(ValidationError):
        UsuarioPersonal(
            full_name="Paciente X",
            email="pac@mificha.com",
            role="patient",
            password_hash="hashed",
        )


def test_create_doctor_account_hashes_temp_password_and_sends_email() -> None:
    uow = FakeUnitOfWork()
    user_repo = InMemoryUserStaffRepository()
    service_repo = InMemoryServiceRepository()
    hasher = BcryptPasswordHasher()
    email_service = CapturingEmailService()

    specialty_id = str(uuid.uuid4())
    service_repo.save(
        ServicioMedico(
            id=specialty_id,
            nombre="Cardiología",
            descripcion="Atención cardiovascular",
            requisitos="Orden médica",
            is_active=True,
        )
    )

    use_case = CreateStaffAccountUseCase(
        uow=uow,
        user_repo=user_repo,
        service_repo=service_repo,
        password_hasher=hasher,
        email_service=email_service,
    )

    created = use_case.execute(
        full_name="Dr. Carlos Mendoza",
        email="carlos.mendoza@mificha.com",
        role="doctor",
        especialidad_id=specialty_id,
    )

    assert created.role == "doctor"
    assert created.especialidad_id == specialty_id
    assert created.persona_id is None
    assert created.must_change_password is True
    assert created.is_active is True
    assert created.email_status == "SENT"
    assert email_service.last_password is not None
    assert len(email_service.last_password) == 12
    assert hasher.verify(email_service.last_password, created.password_hash)
    assert uow.commits == 2


def test_create_doctor_rejects_inactive_or_missing_specialty() -> None:
    uow = FakeUnitOfWork()
    user_repo = InMemoryUserStaffRepository()
    service_repo = InMemoryServiceRepository()
    inactive_id = str(uuid.uuid4())
    service_repo.save(
        ServicioMedico(
            id=inactive_id,
            nombre="Dermatología",
            descripcion="Atención de piel",
            requisitos="Cédula",
            is_active=False,
        )
    )
    use_case = CreateStaffAccountUseCase(
        uow=uow,
        user_repo=user_repo,
        service_repo=service_repo,
        password_hasher=BcryptPasswordHasher(),
        email_service=MockEmailService(),
    )

    with pytest.raises(EspecialidadRequeridaError):
        use_case.execute(
            full_name="Dr. Luis Paz",
            email="luis.paz@mificha.com",
            role="doctor",
            especialidad_id=inactive_id,
        )

    with pytest.raises(EspecialidadRequeridaError):
        use_case.execute(
            full_name="Dr. Luis Paz",
            email="luis.paz2@mificha.com",
            role="doctor",
            especialidad_id=str(uuid.uuid4()),
        )


def test_create_staff_duplicate_email_raises_error() -> None:
    uow = FakeUnitOfWork()
    user_repo = InMemoryUserStaffRepository()
    user_repo.save(
        User(
            id=uuid.uuid4(),
            persona_id=None,
            email="existing@mificha.com",
            password_hash="hashed",
            role="admin",
        )
    )
    use_case = CreateStaffAccountUseCase(
        uow=uow,
        user_repo=user_repo,
        service_repo=InMemoryServiceRepository(),
        password_hasher=BcryptPasswordHasher(),
        email_service=MockEmailService(),
    )

    with pytest.raises(CorreoDuplicadoError):
        use_case.execute(
            full_name="Otro Admin",
            email="existing@mificha.com",
            role="admin",
        )


@pytest.mark.parametrize(
    "email_adapter",
    [MockEmailService(should_succeed=False), ExplodingEmailService()],
)
def test_email_failure_does_not_rollback_created_staff_account(
    email_adapter: IEmailService,
) -> None:
    uow = FakeUnitOfWork()
    user_repo = InMemoryUserStaffRepository()
    use_case = CreateStaffAccountUseCase(
        uow=uow,
        user_repo=user_repo,
        service_repo=InMemoryServiceRepository(),
        password_hasher=BcryptPasswordHasher(),
        email_service=email_adapter,
    )

    created = use_case.execute(
        full_name="Admin Resiliente",
        email="resiliente@mificha.com",
        role="admin",
    )

    assert created.email_status == "PENDING_RETRY"
    assert uow.commits == 1
    assert uow.rollbacks == 0
    assert user_repo.find_by_id(created.id) is created


def test_list_update_status_and_resend_credentials() -> None:
    uow = FakeUnitOfWork()
    user_repo = InMemoryUserStaffRepository()
    hasher = BcryptPasswordHasher()

    patient = User(
        id=uuid.uuid4(),
        persona_id=uuid.uuid4(),
        email="patient@mificha.com",
        password_hash="hashed",
        role="patient",
    )
    doctor = User(
        id=uuid.uuid4(),
        persona_id=None,
        email="doc@mificha.com",
        password_hash=hasher.hash("OldTempPass1!"),
        role="doctor",
        full_name="Dr. Gomez",
        especialidad_id=str(uuid.uuid4()),
        email_status="PENDING_RETRY",
    )
    user_repo.save(patient)
    user_repo.save(doctor)

    staff = ListStaffAccountsUseCase(user_repo).execute(role="doctor", is_active=True)
    assert [u.id for u in staff] == [doctor.id]

    toggled = UpdateStaffStatusUseCase(uow=uow, user_repo=user_repo).execute(
        user_id=doctor.id,
        is_active=False,
    )
    assert toggled.is_active is False

    with pytest.raises(StaffNotFoundError):
        UpdateStaffStatusUseCase(uow=uow, user_repo=user_repo).execute(
            user_id=patient.id,
            is_active=False,
        )

    email_service = CapturingEmailService()
    resent = ResendStaffCredentialsUseCase(
        uow=uow,
        user_repo=user_repo,
        password_hasher=hasher,
        email_service=email_service,
    ).execute(user_id=doctor.id)

    assert resent.email_status == "SENT"
    assert email_service.last_password is not None
    assert hasher.verify(email_service.last_password, resent.password_hash)

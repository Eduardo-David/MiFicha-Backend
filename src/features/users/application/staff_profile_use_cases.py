"""Self-service updates for hospital staff accounts."""

from dataclasses import replace
from datetime import datetime, timezone
from uuid import UUID

from src.features.users.application.exceptions import (
    EntityAlreadyExistsException,
    InvalidCredentialsException,
)
from src.features.users.application.ports import IUnitOfWork
from src.features.users.domain.exceptions import ValidationError
from src.features.users.domain.models import Persona
from src.features.users.domain.ports import IPersonaRepository, IPasswordHasher, IUserRepository


class UpdateStaffProfileUseCase:
    def __init__(
        self,
        uow: IUnitOfWork,
        user_repo: IUserRepository,
        persona_repo: IPersonaRepository,
        password_hasher: IPasswordHasher,
    ) -> None:
        self.uow = uow
        self.user_repo = user_repo
        self.persona_repo = persona_repo
        self.password_hasher = password_hasher

    def execute(
        self,
        user_id: UUID,
        *,
        full_name: str | None,
        email: str | None,
        identity_card: str | None,
        phone: str | None,
        current_password: str | None,
        consultorio: str | None = None,
        update_consultorio: bool = False,
    ) -> None:
        with self.uow:
            user = self.user_repo.lock_by_id(user_id)
            if user is None or not user.is_active or user.role not in ("doctor", "admin"):
                raise InvalidCredentialsException()

            if email is not None and email != user.email:
                if current_password is None or not self.password_hasher.verify(current_password, user.password_hash):
                    raise InvalidCredentialsException("Contraseña actual incorrecta o requerida")
                match = self.user_repo.find_by_email(email)
                if match is not None and match.id != user.id:
                    raise EntityAlreadyExistsException("email", "El correo ya está registrado")
                user.email = email

            if update_consultorio:
                user.consultorio = (consultorio or "").strip() or None

            if full_name is not None:
                user.full_name = full_name

            if full_name is not None or identity_card is not None or phone is not None:
                persona = self.persona_repo.find_by_id(user.persona_id) if user.persona_id else None
                first_name, _, last_name = (user.full_name or "").partition(" ")
                names = {"first_name": first_name, "last_name": last_name.strip()}
                if identity_card is not None:
                    match = self.persona_repo.find_by_identity_card(identity_card)
                    if match is not None and match.id != user.persona_id:
                        raise EntityAlreadyExistsException("identity_card", "La cédula ya está registrada")

                if persona is None:
                    persona = Persona(identity_card=identity_card, phone=phone, **names)
                    user.persona_id = persona.id
                else:
                    persona = replace(
                        persona,
                        identity_card=persona.identity_card if identity_card is None else identity_card,
                        phone=persona.phone if phone is None else phone,
                        **(names if full_name is not None else {}),
                    )
                self.persona_repo.save(persona)

            user.last_profile_update = datetime.now(timezone.utc)
            self.user_repo.save(user)
            self.uow.commit()


class ChangeStaffPasswordUseCase:
    def __init__(self, uow: IUnitOfWork, user_repo: IUserRepository, password_hasher: IPasswordHasher):
        self.uow = uow
        self.user_repo = user_repo
        self.password_hasher = password_hasher

    def execute(
        self, user_id: UUID, current_password: str, new_password: str, confirm_password: str | None,
    ) -> None:
        if len(new_password) < 8 or len(new_password.encode("utf-8")) > 72:
            raise ValidationError("La nueva contraseña requiere al menos 8 caracteres y un máximo de 72 bytes")
        if confirm_password is not None and confirm_password != new_password:
            raise ValidationError("La confirmación no coincide con la nueva contraseña")

        with self.uow:
            user = self.user_repo.lock_by_id(user_id)
            if user is None or not user.is_active or user.role not in ("doctor", "admin", "patient"):
                raise InvalidCredentialsException()
            if not self.password_hasher.verify(current_password, user.password_hash):
                raise InvalidCredentialsException("Contraseña actual incorrecta")
            if self.password_hasher.verify(new_password, user.password_hash):
                raise ValidationError("La nueva contraseña debe ser distinta de la actual")

            user.password_hash = self.password_hasher.hash(new_password)
            user.must_change_password = False
            self.user_repo.save(user)
            self.uow.commit()

"""SQLModel/SQLAlchemy implementation of repositories and Unit of Work."""

from __future__ import annotations

import uuid
from datetime import timezone
from typing import List, Optional

from sqlmodel import Session, select

from src.features.users.data.models import (
    User as DbUser,
    Persona as DbPersona,
    Device as DbDevice,
)
from src.features.users.domain.models import (
    User as DomainUser,
    Persona as DomainPersona,
    Device as DomainDevice,
)
from src.features.users.domain.ports import (
    IUserRepository,
    IPersonaRepository,
    IDeviceRepository,
    IStaffRepository,
)
from src.features.users.application.ports import IUnitOfWork


class SqlAlchemyUnitOfWork(IUnitOfWork):
    """Manages database transactions."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def __enter__(self) -> IUnitOfWork:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is not None:
            self.rollback()

    def commit(self) -> None:
        self.session.commit()

    def rollback(self) -> None:
        self.session.rollback()


class SqlAlchemyUserRepository(IUserRepository, IStaffRepository):
    """Repository adapter backed by SQLModel/PostgreSQL."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _to_domain(db_user: DbUser) -> DomainUser:
        return DomainUser(
            id=db_user.id,
            persona_id=db_user.persona_id,
            email=db_user.email,
            password_hash=db_user.password_hash,
            role=db_user.role,
            last_profile_update=db_user.last_profile_update,
            full_name=db_user.full_name,
            especialidad_id=db_user.especialidad_id,
            is_active=db_user.is_active,
            must_change_password=db_user.must_change_password,
            email_status=db_user.email_status,
            consultorio=db_user.consultorio,
        )

    def save(self, user: DomainUser) -> None:
        """Persist or update a user."""
        statement = select(DbUser).where(DbUser.id == user.id)
        db_user = self.session.exec(statement).first()
        lpu = user.last_profile_update
        if lpu.tzinfo is None:
            lpu = lpu.replace(tzinfo=timezone.utc)

        if db_user is None:
            db_user = DbUser(
                id=user.id,
                persona_id=user.persona_id,
                email=user.email,
                password_hash=user.password_hash,
                role=user.role,
                last_profile_update=lpu,
                full_name=user.full_name,
                especialidad_id=user.especialidad_id,
                is_active=user.is_active,
                must_change_password=user.must_change_password,
                email_status=user.email_status,
                consultorio=user.consultorio,
            )
            self.session.add(db_user)
        else:
            db_user.persona_id = user.persona_id
            db_user.email = user.email
            db_user.password_hash = user.password_hash
            db_user.role = user.role
            db_user.last_profile_update = lpu
            db_user.full_name = user.full_name
            db_user.especialidad_id = user.especialidad_id
            db_user.is_active = user.is_active
            db_user.must_change_password = user.must_change_password
            db_user.email_status = user.email_status
            db_user.consultorio = user.consultorio
        self.session.flush()

    def find_by_id(self, user_id: uuid.UUID) -> Optional[DomainUser]:
        """Find a user by id."""
        statement = select(DbUser).where(DbUser.id == user_id)
        db_user = self.session.exec(statement).first()
        if db_user is None:
            return None
        return self._to_domain(db_user)

    def lock_by_id(self, user_id: uuid.UUID) -> Optional[DomainUser]:
        statement = (
            select(DbUser).where(DbUser.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        row = self.session.exec(statement).first()
        return self._to_domain(row) if row is not None else None

    def find_by_email(self, email: str) -> Optional[DomainUser]:
        """Find a user by email address."""
        statement = select(DbUser).where(DbUser.email == email)
        db_user = self.session.exec(statement).first()
        if db_user is None:
            return None
        return self._to_domain(db_user)

    def list_staff(
        self,
        role: Optional[str] = None,
        is_active: Optional[bool] = None,
    ) -> List[DomainUser]:
        """List staff users (doctor/admin) with optional role and status filters."""
        statement = select(DbUser).where(DbUser.role.in_(["doctor", "admin"]))
        if role is not None:
            statement = statement.where(DbUser.role == role)
        if is_active is not None:
            statement = statement.where(DbUser.is_active.is_(is_active))
        statement = statement.order_by(DbUser.created_at.desc())
        return [self._to_domain(item) for item in self.session.exec(statement).all()]

    def delete(self, user_id: uuid.UUID) -> None:
        """Delete a user by id."""
        statement = select(DbUser).where(DbUser.id == user_id)
        db_user = self.session.exec(statement).first()
        if db_user:
            self.session.delete(db_user)
            self.session.flush()

    def list_doctors_by_specialty(
        self,
        specialty_id: str,
        is_active: bool = True,
    ) -> List[DomainUser]:
        """List active doctors filtered by specialty (especialidad_id).
        
        Filters:
        - role == "doctor"
        - is_active matches the provided value
        - especialidad_id matches the provided specialty_id (converted to string for comparison)
        """
        statement = select(DbUser).where(
            DbUser.role == "doctor",
            DbUser.is_active.is_(is_active),
            DbUser.especialidad_id == specialty_id,
        )
        return [self._to_domain(item) for item in self.session.exec(statement).all()]


class SqlAlchemyPersonaRepository(IPersonaRepository):
    """Persona repository adapter backed by SQLModel/PostgreSQL."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def save(self, persona: DomainPersona) -> None:
        statement = select(DbPersona).where(DbPersona.id == persona.id)
        db_persona = self.session.exec(statement).first()
        if db_persona is None:
            db_persona = DbPersona(
                id=persona.id,
                first_name=persona.first_name,
                last_name=persona.last_name,
                identity_card=persona.identity_card,
                birth_date=persona.birth_date,
                phone=persona.phone,
            )
            self.session.add(db_persona)
        else:
            db_persona.first_name = persona.first_name
            db_persona.last_name = persona.last_name
            db_persona.identity_card = persona.identity_card
            db_persona.birth_date = persona.birth_date
            db_persona.phone = persona.phone
        self.session.flush()

    def find_by_id(self, persona_id: uuid.UUID) -> Optional[DomainPersona]:
        statement = select(DbPersona).where(DbPersona.id == persona_id)
        db_persona = self.session.exec(statement).first()
        if db_persona is None:
            return None
        domain = DomainPersona(
            id=db_persona.id,
            first_name=db_persona.first_name,
            last_name=db_persona.last_name,
            identity_card=db_persona.identity_card,
            email=None, 
            phone=db_persona.phone,
        )
        domain.birth_date = db_persona.birth_date
        return domain

    def find_by_identity_card(self, identity_card: str) -> Optional[DomainPersona]:
        statement = select(DbPersona).where(DbPersona.identity_card == identity_card)
        db_persona = self.session.exec(statement).first()
        if db_persona is None:
            return None
        domain = DomainPersona(
            id=db_persona.id,
            first_name=db_persona.first_name,
            last_name=db_persona.last_name,
            identity_card=db_persona.identity_card,
            email=None,
            phone=db_persona.phone,
        )
        domain.birth_date = db_persona.birth_date
        return domain

    def delete(self, persona_id: uuid.UUID) -> None:
        """Delete a persona by id."""
        statement = select(DbPersona).where(DbPersona.id == persona_id)
        db_persona = self.session.exec(statement).first()
        if db_persona:
            self.session.delete(db_persona)
            self.session.flush()


class SqlAlchemyDeviceRepository(IDeviceRepository):
    """Device repository adapter backed by SQLModel/PostgreSQL."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def save(self, device: DomainDevice) -> None:
        statement = select(DbDevice).where(DbDevice.id == device.id)
        db_device = self.session.exec(statement).first()
        if db_device is None:
            db_device = DbDevice(
                id=device.id,
                user_id=device.user_id,
                android_id=device.android_id,
            )
            self.session.add(db_device)
        else:
            db_device.android_id = device.android_id
            db_device.user_id = device.user_id
        self.session.flush()

    def find_by_android_id(self, android_id: str) -> Optional[DomainDevice]:
        statement = select(DbDevice).where(DbDevice.android_id == android_id)
        db_device = self.session.exec(statement).first()
        if db_device is None:
            return None
        return DomainDevice(
            id=db_device.id,
            user_id=db_device.user_id,
            android_id=db_device.android_id,
        )

    def delete_by_user_id(self, user_id: uuid.UUID) -> None:
        statement = select(DbDevice).where(DbDevice.user_id == user_id)
        devices = self.session.exec(statement).all()
        for device in devices:
            self.session.delete(device)
        self.session.flush()

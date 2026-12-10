"""Pure domain entities for User Management.

Zero external dependencies: only Python standard library.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from typing import Optional

from .exceptions import (
    EspecialidadRequeridaError,
    RestriccionTiempoException,
    ValidationError,
)


# Module-level compiled regex patterns for performance
_EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_IDENTITY_CARD_REGEX = re.compile(r"^[A-Za-z0-9]{5,}(-[A-Za-z0-9]+)?$")
_PHONE_REGEX = re.compile(r"^[67]\d{7}$")

_VALID_ROLES = {"dev", "admin", "doctor", "patient"}


class RolPersonal(str, Enum):
    """Staff roles managed by hospital administrators (CU-11)."""

    DOCTOR = "doctor"
    ADMIN = "admin"


class EmailStatus(str, Enum):
    """Delivery state for temporary credential dispatch."""

    SENT = "SENT"
    PENDING_RETRY = "PENDING_RETRY"


def _generate_uuid() -> uuid.UUID:
    """Factory for UUID generation (allows mocking in tests)."""
    return uuid.uuid4()


@dataclass(slots=True)
class Persona:
    """Represents the physical identity of a human.

    Invariants:
    - identity_card: alphanumeric, min 5 chars, optional hyphen + alphanumeric extension
    - email: RFC-compliant pattern (contains @ and valid domain with dot) if provided
    - phone: Bolivian format - starts with 6 or 7, 8 digits, numbers only
    """

    id: uuid.UUID = field(default_factory=_generate_uuid)
    first_name: str = ""
    last_name: str = ""
    identity_card: Optional[str] = ""
    birth_date: Optional[date] = None
    email: Optional[str] = None
    phone: Optional[str] = ""

    def __post_init__(self) -> None:
        """Validate all invariants on construction."""
        self._validate_identity_card()
        self._validate_email()
        self._validate_phone()

    def _validate_identity_card(self) -> None:
        if self.identity_card is None:
            return
        if not self.identity_card:
            raise ValidationError("identity_card cannot be empty", field="identity_card")
        if not _IDENTITY_CARD_REGEX.match(self.identity_card):
            raise ValidationError(
                "identity_card must be alphanumeric (min 5 chars), "
                "optional hyphen followed by alphanumeric extension",
                field="identity_card",
            )

    def _validate_email(self) -> None:
        if self.email is None:
            return
        if not self.email:
            raise ValidationError("email cannot be empty", field="email")
        if not _EMAIL_REGEX.match(self.email):
            raise ValidationError(
                "email must contain @ and a valid domain with a dot",
                field="email",
            )

    def _validate_phone(self) -> None:
        if self.phone is None:
            return
        if not self.phone:
            raise ValidationError("phone cannot be empty", field="phone")
        if not _PHONE_REGEX.match(self.phone):
            raise ValidationError(
                "phone must be a valid Bolivian number: "
                "start with 6 or 7, 8 digits, numbers only",
                field="phone",
            )


@dataclass(slots=True)
class User:
    """Represents the system credentials, security state, and access permissions.

    Behavior (Information Expert):
    - update_profile: enforces 24-hour cooldown on profile modifications
    """

    id: uuid.UUID = field(default_factory=_generate_uuid)
    persona_id: Optional[uuid.UUID] = field(default_factory=_generate_uuid)
    email: str = ""
    password_hash: str = ""
    role: str = ""
    last_profile_update: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    full_name: Optional[str] = None
    especialidad_id: Optional[str] = None
    is_active: bool = True
    must_change_password: bool = False
    email_status: Optional[str] = None
    consultorio: Optional[str] = None

    def __post_init__(self) -> None:
        """Validate role on construction."""
        self._validate_role()

    def _validate_role(self) -> None:
        if not self.role:
            raise ValidationError("role cannot be empty", field="role")
        if self.role not in _VALID_ROLES:
            raise ValidationError(
                f"role must be one of: {', '.join(sorted(_VALID_ROLES))}",
                field="role",
            )

    def update_profile(
        self,
        new_email: Optional[str] = None,
        current_time: Optional[datetime] = None,
    ) -> None:
        """Update user's profile with 24-hour cooldown enforcement.

        Args:
            new_email: The new email address to set (optional).
            current_time: Current UTC time. If None, uses datetime.now(timezone.utc).

        Raises:
            ValidationError: If new_email is invalid.
            RestriccionTiempoException: If less than 24 hours have passed
                since last_profile_update.
        """
        now = current_time if current_time is not None else datetime.now(timezone.utc)

        # Validate new email format if provided
        if new_email is not None:
            if not new_email:
                raise ValidationError("email cannot be empty", field="email")
            if not _EMAIL_REGEX.match(new_email):
                raise ValidationError(
                    "email must contain @ and a valid domain with a dot",
                    field="email",
                )

        # 24-hour cooldown validation
        lpu = self.last_profile_update
        if now.tzinfo is not None and lpu.tzinfo is None:
            lpu = lpu.replace(tzinfo=timezone.utc)
        elif now.tzinfo is None and lpu.tzinfo is not None:
            lpu = lpu.replace(tzinfo=None)

        elapsed = now - lpu
        cooldown = timedelta(hours=24)

        if elapsed < cooldown:
            remaining = cooldown - elapsed
            raise RestriccionTiempoException(time_remaining=remaining)

        # Update allowed
        if new_email is not None:
            self.email = new_email
        self.last_profile_update = now

    def activar(self) -> None:
        """Logically activate the user account."""
        self.is_active = True

    def inactivar(self) -> None:
        """Logically deactivate the user account preserving historical records."""
        self.is_active = False

    def cambiar_estado(self, is_active: bool) -> None:
        """Apply logical active status transition."""
        if is_active:
            self.activar()
        else:
            self.inactivar()

    def mark_email_sent(self) -> None:
        """Record successful credential email delivery."""
        self.email_status = EmailStatus.SENT.value

    def mark_email_pending_retry(self) -> None:
        """Mark credential email for administrative retry after delivery failure."""
        self.email_status = EmailStatus.PENDING_RETRY.value


@dataclass(slots=True)
class UsuarioPersonal:
    """Domain entity enforcing staff creation invariants (doctor/admin)."""

    full_name: str
    email: str
    role: str
    password_hash: str
    especialidad_id: Optional[str] = None
    id: uuid.UUID = field(default_factory=_generate_uuid)
    is_active: bool = True
    must_change_password: bool = True
    email_status: str = EmailStatus.PENDING_RETRY.value
    consultorio: str = "Por definir"

    def __post_init__(self) -> None:
        self.full_name = self.full_name.strip() if isinstance(self.full_name, str) else ""
        if not self.full_name:
            raise ValidationError("full_name cannot be empty", field="full_name")

        self.email = self.email.strip() if isinstance(self.email, str) else ""
        if not self.email or not _EMAIL_REGEX.match(self.email):
            raise ValidationError(
                "email must contain @ and a valid domain with a dot",
                field="email",
            )

        self.consultorio = (self.consultorio or "").strip() or "Por definir"

        if self.role not in {RolPersonal.DOCTOR.value, RolPersonal.ADMIN.value}:
            raise ValidationError(
                "staff role must be doctor or admin",
                field="role",
            )

        if self.role == RolPersonal.DOCTOR.value:
            if not self.especialidad_id or not self.especialidad_id.strip():
                raise EspecialidadRequeridaError()
            self.especialidad_id = self.especialidad_id.strip()
        elif self.especialidad_id is not None:
            raise ValidationError(
                "admin accounts cannot have an especialidad_id",
                field="especialidad_id",
            )

    def to_user(self) -> User:
        """Convert to the unified User domain entity for persistence."""
        return User(
            id=self.id,
            persona_id=None,
            email=self.email,
            password_hash=self.password_hash,
            role=self.role,
            full_name=self.full_name,
            especialidad_id=self.especialidad_id,
            is_active=self.is_active,
            must_change_password=self.must_change_password,
            email_status=self.email_status,
            consultorio=self.consultorio,
        )


@dataclass(slots=True)
class Device:
    """Represents a physical mobile terminal bound to a user account."""

    id: uuid.UUID = field(default_factory=_generate_uuid)
    user_id: uuid.UUID = field(default_factory=_generate_uuid)
    android_id: str = ""

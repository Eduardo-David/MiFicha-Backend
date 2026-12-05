"""Unit tests for Medical Token Reservation domain and use cases (CU-03 / B-002)."""

from __future__ import annotations

import threading
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Optional

import pytest

from src.features.appointments.application.ports import (
    DailyScheduleConfig,
    IAppointmentUnitOfWork,
    IScheduleQuotaProvider,
)
from src.features.appointments.application.reserve_token_use_case import (
    GetQueueStatusUseCase,
    ReserveTokenUseCase,
)
from src.features.appointments.domain.exceptions import (
    AppointmentValidationError,
    CuposAgotadosError,
    FichaActivaDuplicadaError,
    PacienteSancionadoError,
)
from src.features.appointments.domain.models import (
    EstadoFicha,
    FichaMedica,
    SancionPaciente,
)
from src.features.appointments.domain.ports import (
    IQueueNotifier,
    ISanctionRepository,
    ITokenRepository,
    QueueSnapshot,
)
from src.features.services.domain.models import ServicioMedico
from src.features.services.domain.ports import IServiceRepository
from src.features.users.domain.models import User
from src.features.users.domain.ports import IUserRepository


class InMemoryTokenRepository(ITokenRepository):
    def __init__(self) -> None:
        self.tokens: Dict[uuid.UUID, FichaMedica] = {}
        self._counters: Dict[tuple, int] = {}
        self._lock = threading.Lock()

    def save(self, token: FichaMedica) -> None:
        self.tokens[token.id] = token

    def find_by_id(self, token_id: uuid.UUID) -> Optional[FichaMedica]:
        return self.tokens.get(token_id)

    def find_active_by_patient_and_service(
        self,
        paciente_id: uuid.UUID,
        service_id: str,
    ) -> Optional[FichaMedica]:
        for token in self.tokens.values():
            if (
                token.paciente_id == paciente_id
                and token.service_id == service_id
                and token.estado == EstadoFicha.EN_ESPERA
            ):
                return token
        return None

    def acquire_next_token_number(
        self,
        service_id: str,
        doctor_id: uuid.UUID,
        target_date: date,
        max_quota: int,
    ) -> int:
        key = (service_id, doctor_id, target_date)
        with self._lock:
            active_count = sum(
                1
                for t in self.tokens.values()
                if (t.service_id, t.doctor_id, t.target_date) == key
                and t.estado != EstadoFicha.CANCELADA_POR_USUARIO
            )
            if active_count >= max_quota:
                raise CuposAgotadosError()
            next_num = self._counters.get(key, 0) + 1
            self._counters[key] = next_num
            return next_num

    def count_tokens_ahead(self, token: FichaMedica) -> int:
        return sum(
            1
            for t in self.tokens.values()
            if t.service_id == token.service_id
            and t.target_date == token.target_date
            and t.estado == EstadoFicha.EN_ESPERA
            and t.token_number < token.token_number
        )

    def get_queue_snapshot(self, service_id: str, target_date: date) -> QueueSnapshot:
        matching = [
            t
            for t in self.tokens.values()
            if t.service_id == service_id and t.target_date == target_date
        ]
        serving = max(
            (t.token_number for t in matching if t.estado == EstadoFicha.ATENDIENDO),
            default=0,
        )
        total_issued = sum(
            1 for t in matching if t.estado != EstadoFicha.CANCELADA_POR_USUARIO
        )
        in_line = sum(1 for t in matching if t.estado == EstadoFicha.EN_ESPERA)
        return QueueSnapshot(
            service_id=service_id,
            current_serving_number=serving,
            total_tokens_issued=total_issued,
            tokens_in_line=in_line,
        )

    def find_pending_alert_tokens(
        self, service_id: str, target_date: date
    ) -> List[FichaMedica]:
        return [
            t
            for t in self.tokens.values()
            if t.service_id == service_id
            and t.target_date == target_date
            and t.estado == EstadoFicha.EN_ESPERA
            and not t.alerta_enviada
            and t.umbral_alerta is not None
        ]


class InMemorySanctionRepository(ISanctionRepository):
    def __init__(self) -> None:
        self.sanctions: Dict[uuid.UUID, SancionPaciente] = {}

    def find_active_for_patient(
        self,
        paciente_id: uuid.UUID,
        current_time: Optional[datetime] = None,
    ) -> Optional[SancionPaciente]:
        for sanction in self.sanctions.values():
            if sanction.paciente_id == paciente_id and sanction.esta_activa(current_time):
                return sanction
        return None

    def find_by_id(self, sanction_id: uuid.UUID) -> Optional[SancionPaciente]:
        return self.sanctions.get(sanction_id)

    def find_by_appointment_id(
        self,
        appointment_id: uuid.UUID,
    ) -> Optional[SancionPaciente]:
        for sanction in self.sanctions.values():
            if sanction.appointment_id == appointment_id:
                return sanction
        return None

    def save(self, sanction: SancionPaciente) -> None:
        self.sanctions[sanction.id] = sanction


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


class InMemoryUserRepository(IUserRepository):
    def __init__(self) -> None:
        self.users: Dict[uuid.UUID, User] = {}

    def save(self, user: User) -> None:
        self.users[user.id] = user

    def find_by_id(self, user_id: uuid.UUID) -> Optional[User]:
        return self.users.get(user_id)

    def find_by_email(self, email: str) -> Optional[User]:
        return None

    def delete(self, user_id: uuid.UUID) -> None:
        self.users.pop(user_id, None)


class FakeUnitOfWork(IAppointmentUnitOfWork):
    def __init__(self) -> None:
        self.committed = False

    def __enter__(self) -> IAppointmentUnitOfWork:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is not None:
            self.rollback()

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.committed = False


class RecordingQueueNotifier(IQueueNotifier):
    def __init__(self) -> None:
        self.events: List[dict] = []

    def notify_queue_updated(
        self,
        service_id: str,
        current_serving_number: int,
        total_tokens_issued: int,
    ) -> None:
        self.events.append(
            {
                "event": "QUEUE_UPDATED",
                "service_id": service_id,
                "current_serving_number": current_serving_number,
                "total_tokens_issued": total_tokens_issued,
            }
        )


class FixedScheduleProvider(IScheduleQuotaProvider):
    def __init__(self, start_time: time = time(8, 0), max_tokens: int = 16) -> None:
        self.start_time = start_time
        self.max_tokens = max_tokens

    def get_daily_config(
        self,
        service_id: str,
        doctor_id: uuid.UUID,
        target_date: date,
    ) -> DailyScheduleConfig:
        return DailyScheduleConfig(
            start_time=self.start_time,
            max_tokens=self.max_tokens,
        )


def test_calculate_estimated_time_15_min_increments() -> None:
    target = date(2026, 12, 5)
    t1 = FichaMedica.calculate_estimated_time(target, time(8, 0), 1)
    t5 = FichaMedica.calculate_estimated_time(target, time(8, 0), 5)

    assert t1 == datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
    assert t5 == datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)

    with pytest.raises(AppointmentValidationError):
        FichaMedica.calculate_estimated_time(target, time(8, 0), 0)


def test_sancion_paciente_esta_activa_and_remaining_hours() -> None:
    now = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
    sanction = SancionPaciente(
        paciente_id=uuid.uuid4(),
        start_time=now,
        expires_at=now + timedelta(hours=48),
    )

    assert sanction.esta_activa(now + timedelta(hours=12)) is True
    assert sanction.remaining_hours(now + timedelta(hours=12)) == 36.0
    assert sanction.esta_activa(now + timedelta(hours=48)) is False

    sanction.is_active = False
    assert sanction.esta_activa(now + timedelta(hours=1)) is False


def test_reserve_token_success_and_queue_status() -> None:
    token_repo = InMemoryTokenRepository()
    sanction_repo = InMemorySanctionRepository()
    service_repo = InMemoryServiceRepository()
    user_repo = InMemoryUserRepository()
    notifier = RecordingQueueNotifier()

    service_id = uuid.uuid4()
    service_repo.save(
        ServicioMedico(
            id=str(service_id),
            nombre="Pediatría",
            descripcion="Atención infantil",
            requisitos="Carnet",
        )
    )
    doctor_id = uuid.uuid4()
    user_repo.save(
        User(
            id=doctor_id,
            persona_id=None,
            email="doc@mificha.com",
            password_hash="h",
            role="doctor",
            especialidad_id=str(service_id),
        )
    )

    use_case = ReserveTokenUseCase(
        uow=FakeUnitOfWork(),
        token_repo=token_repo,
        sanction_repo=sanction_repo,
        service_repo=service_repo,
        user_repo=user_repo,
        queue_notifier=notifier,
        schedule_provider=FixedScheduleProvider(start_time=time(8, 0), max_tokens=10),
    )

    target = date(2026, 12, 5)
    first = use_case.execute(uuid.uuid4(), service_id, doctor_id, target)
    second = use_case.execute(uuid.uuid4(), service_id, doctor_id, target)

    assert first["token_number"] == 1
    assert first["tokens_ahead"] == 0
    assert first["status"] == "EN_ESPERA"
    assert second["token_number"] == 2
    assert second["tokens_ahead"] == 1
    assert len(notifier.events) == 2

    status_dto = GetQueueStatusUseCase(token_repo).execute(service_id, target)
    assert status_dto["total_tokens_issued"] == 2
    assert status_dto["tokens_in_line"] == 2
    assert status_dto["estimated_wait_minutes"] == 30


def test_reserve_token_rejects_sanctioned_duplicate_and_full_quota() -> None:
    token_repo = InMemoryTokenRepository()
    sanction_repo = InMemorySanctionRepository()
    service_repo = InMemoryServiceRepository()
    user_repo = InMemoryUserRepository()
    notifier = RecordingQueueNotifier()

    service_id = uuid.uuid4()
    service_repo.save(
        ServicioMedico(
            id=str(service_id),
            nombre="Cardiología",
            descripcion="Atención cardiovascular",
            requisitos="Orden",
        )
    )
    doctor_id = uuid.uuid4()
    user_repo.save(
        User(
            id=doctor_id,
            persona_id=None,
            email="doc2@mificha.com",
            password_hash="h",
            role="doctor",
            especialidad_id=str(service_id),
        )
    )

    now = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
    sanctioned_patient = uuid.uuid4()
    sanction_repo.save(
        SancionPaciente(
            paciente_id=sanctioned_patient,
            start_time=now,
            expires_at=now + timedelta(hours=48),
        )
    )

    use_case = ReserveTokenUseCase(
        uow=FakeUnitOfWork(),
        token_repo=token_repo,
        sanction_repo=sanction_repo,
        service_repo=service_repo,
        user_repo=user_repo,
        queue_notifier=notifier,
        schedule_provider=FixedScheduleProvider(max_tokens=1),
    )

    with pytest.raises(PacienteSancionadoError) as sanc_exc:
        use_case.execute(sanctioned_patient, service_id, doctor_id, date(2026, 12, 5), now)
    assert "2026-12-07T08:00:00Z" in str(sanc_exc.value)

    patient_a = uuid.uuid4()
    use_case.execute(patient_a, service_id, doctor_id, date(2026, 12, 5), now)

    with pytest.raises(FichaActivaDuplicadaError):
        use_case.execute(patient_a, service_id, doctor_id, date(2026, 12, 5), now)

    with pytest.raises(CuposAgotadosError):
        use_case.execute(uuid.uuid4(), service_id, doctor_id, date(2026, 12, 5), now)

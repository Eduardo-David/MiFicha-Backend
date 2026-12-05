"""Unit tests for Doctor Consultation Flow & Attendance Transitions (CU-07 / B-006)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Optional

import pytest

from src.features.appointments.application.consultation_flow_use_case import (
    ConsultationFlowUseCase,
)
from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.events import InasistenciaRegistradaEvent
from src.features.appointments.domain.exceptions import (
    ConsultationForbiddenError,
    ToleranciaNoExpiradaError,
    TransicionEstadoInvalidaError,
)
from src.features.appointments.domain.models import EstadoFicha, FichaMedica
from src.features.appointments.domain.ports import (
    IAbsenceEventPublisher,
    IQueueNotifier,
    ITokenRepository,
    QueueSnapshot,
)


class _DummyUoW(IAppointmentUnitOfWork):
    def __init__(self) -> None:
        self.committed = False

    def __enter__(self) -> _DummyUoW:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        pass


class _MemTokenRepo(ITokenRepository):
    def __init__(self) -> None:
        self.tokens: Dict[uuid.UUID, FichaMedica] = {}

    def save(self, token: FichaMedica) -> None:
        self.tokens[token.id] = token

    def find_by_id(self, token_id: uuid.UUID) -> Optional[FichaMedica]:
        return self.tokens.get(token_id)

    def find_active_by_patient_and_service(self, paciente_id: uuid.UUID, service_id: str) -> Optional[FichaMedica]:
        return None

    def acquire_next_token_number(self, service_id: str, doctor_id: uuid.UUID, target_date: date, max_quota: int) -> int:
        return 1

    def count_tokens_ahead(self, token: FichaMedica) -> int:
        return 0

    def get_queue_snapshot(self, service_id: str, target_date: date) -> QueueSnapshot:
        serving = max((t.token_number for t in self.tokens.values() if t.estado == EstadoFicha.ATENDIENDO), default=0)
        return QueueSnapshot(service_id=service_id, current_serving_number=serving, total_tokens_issued=len(self.tokens), tokens_in_line=0)

    def find_pending_alert_tokens(self, service_id: str, target_date: date) -> List[FichaMedica]:
        return []


class _SpyQueueNotifier(IQueueNotifier):
    def __init__(self) -> None:
        self.events: List[dict] = []

    def notify_queue_updated(self, service_id: str, current_serving_number: int, total_tokens_issued: int) -> None:
        self.events.append({"service_id": service_id, "serving": current_serving_number, "total": total_tokens_issued})


class _SpyPublisher(IAbsenceEventPublisher):
    def __init__(self) -> None:
        self.published: List[InasistenciaRegistradaEvent] = []

    async def publish_absence(self, event: InasistenciaRegistradaEvent) -> None:
        self.published.append(event)


def _make_token(doctor_id: uuid.UUID) -> FichaMedica:
    return FichaMedica(
        paciente_id=uuid.uuid4(),
        service_id=str(uuid.uuid4()),
        doctor_id=doctor_id,
        target_date=date(2026, 6, 15),
        token_number=1,
        estimated_time=datetime(2026, 6, 15, 8, 0, tzinfo=timezone.utc),
    )


def test_state_machine_enforces_sequential_transitions():
    token = _make_token(uuid.uuid4())
    with pytest.raises(TransicionEstadoInvalidaError):
        token.finalizar_atencion()
    with pytest.raises(TransicionEstadoInvalidaError):
        token.marcar_no_atendido()

    call_time = datetime(2026, 6, 15, 8, 0, tzinfo=timezone.utc)
    token.llamar(current_time=call_time)
    assert token.estado == EstadoFicha.ATENDIENDO
    assert token.called_at == call_time
    assert token.tolerance_expires_at == call_time + timedelta(minutes=10)

    # Calling twice fails
    with pytest.raises(TransicionEstadoInvalidaError):
        token.llamar(current_time=call_time)

    # Completing consultation succeeds from ATENDIENDO
    end_time = call_time + timedelta(minutes=12)
    token.finalizar_atencion(current_time=end_time)
    assert token.estado == EstadoFicha.ATENDIDO
    assert token.completed_at == end_time


def test_rn06_tolerance_gate_blocks_early_absent_and_emits_event_after_10_min():
    token = _make_token(uuid.uuid4())
    call_time = datetime(2026, 6, 15, 8, 0, tzinfo=timezone.utc)
    token.llamar(current_time=call_time)

    # 9m59s elapsed -> ToleranciaNoExpiradaError
    with pytest.raises(ToleranciaNoExpiradaError):
        token.marcar_no_atendido(current_time=call_time + timedelta(minutes=9, seconds=59))
    assert token.estado == EstadoFicha.ATENDIENDO

    # Exactly 10m -> allowed and emits InasistenciaRegistradaEvent
    absent_time = call_time + timedelta(minutes=10)
    event = token.marcar_no_atendido(current_time=absent_time)
    assert token.estado == EstadoFicha.NO_ATENDIDO
    assert event.paciente_id == token.paciente_id
    assert event.appointment_id == token.id
    assert event.timestamp == absent_time


def test_consultation_use_case_rbac_and_absence_event_publishing():
    doctor_id = uuid.uuid4()
    other_doc = uuid.uuid4()
    repo = _MemTokenRepo()
    token = _make_token(doctor_id)
    repo.save(token)
    uow = _DummyUoW()
    notifier = _SpyQueueNotifier()
    publisher = _SpyPublisher()
    uc = ConsultationFlowUseCase(uow, repo, notifier, absence_publisher=publisher)

    with pytest.raises(ConsultationForbiddenError):
        asyncio.run(uc.call_patient(token.id, doctor_id, caller_role="patient"))
    with pytest.raises(ConsultationForbiddenError):
        asyncio.run(uc.call_patient(token.id, other_doc, caller_role="doctor"))

    t0 = datetime(2026, 6, 15, 8, 0, tzinfo=timezone.utc)
    res_call = asyncio.run(uc.call_patient(token.id, doctor_id, "doctor", current_time=t0))
    assert res_call["status"] == "ATENDIENDO"
    assert len(notifier.events) == 1

    with pytest.raises(ToleranciaNoExpiradaError):
        asyncio.run(uc.mark_absent(token.id, doctor_id, "doctor", current_time=t0 + timedelta(minutes=5)))

    res_absent = asyncio.run(uc.mark_absent(token.id, doctor_id, "doctor", current_time=t0 + timedelta(minutes=11)))
    assert res_absent["status"] == "NO_ATENDIDO"
    assert res_absent["event_emitted"] == "InasistenciaRegistradaEvent"
    assert len(publisher.published) == 1
    assert publisher.published[0].appointment_id == token.id
    assert len(notifier.events) == 2

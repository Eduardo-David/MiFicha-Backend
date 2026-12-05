"""Unit tests for Voluntary Token Cancellation domain & use case (CU-04 / B-003)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, datetime, time, timezone
from typing import Dict, List, Optional

import pytest

from src.features.appointments.application.cancel_token_use_case import CancelTokenUseCase
from src.features.appointments.application.handlers.check_alerts_handler import (
    CheckProximityAlertsHandler,
)
from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.exceptions import (
    CancelacionExtemporaneaError,
    TokenEstadoInvalidoError,
    TokenNoEncontradoError,
    TokenNoPerteneceAlUsuarioError,
)
from src.features.appointments.domain.models import EstadoFicha, FichaMedica
from src.features.appointments.domain.ports import (
    IDeviceLookupPort,
    IPushNotificationService,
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
        return sum(
            1
            for item in self.tokens.values()
            if item.service_id == token.service_id
            and item.target_date == token.target_date
            and item.estado == EstadoFicha.EN_ESPERA
            and item.token_number < token.token_number
        )

    def get_queue_snapshot(self, service_id: str, target_date: date) -> QueueSnapshot:
        queue_tokens = [
            item for item in self.tokens.values() if item.service_id == service_id and item.target_date == target_date
        ]
        waiting = [item for item in queue_tokens if item.estado == EstadoFicha.EN_ESPERA]
        current = min((item.token_number for item in waiting), default=0)
        return QueueSnapshot(
            service_id=service_id,
            current_serving_number=current,
            total_tokens_issued=len(queue_tokens),
            tokens_in_line=len(waiting),
        )

    def find_pending_alert_tokens(self, service_id: str, target_date: date) -> List[FichaMedica]:
        return [
            item
            for item in self.tokens.values()
            if item.service_id == service_id
            and item.target_date == target_date
            and item.estado == EstadoFicha.EN_ESPERA
            and item.umbral_alerta is not None
            and not item.alerta_enviada
        ]


class _SpyNotifier(IQueueNotifier):
    def __init__(self) -> None:
        self.events: List[dict] = []

    def notify_queue_updated(self, service_id: str, current_serving_number: int, total_tokens_issued: int) -> None:
        self.events.append(
            {
                "service_id": service_id,
                "current_serving_number": current_serving_number,
                "total_tokens_issued": total_tokens_issued,
            }
        )


class _SpyPush(IPushNotificationService):
    def __init__(self) -> None:
        self.alerts: List[dict] = []

    async def send_proximity_alert(self, device_token: str, token_number: int, tokens_remaining: int) -> bool:
        self.alerts.append({"device_token": device_token, "token_number": token_number, "tokens_remaining": tokens_remaining})
        return True

    async def send_push_notification(self, device_token: str, title: str, body: str, sound: str = "alert_sound.mp3") -> bool:
        return True


class _FixedDeviceLookup(IDeviceLookupPort):
    def get_device_token(self, paciente_id: uuid.UUID) -> Optional[str]:
        return f"dev-{paciente_id}"


def _make_token(paciente_id: uuid.UUID, service_id: str, token_number: int, estado: EstadoFicha = EstadoFicha.EN_ESPERA) -> FichaMedica:
    return FichaMedica(
        paciente_id=paciente_id,
        service_id=service_id,
        doctor_id=uuid.uuid4(),
        target_date=date(2026, 6, 15),
        token_number=token_number,
        estimated_time=datetime.combine(date(2026, 6, 15), time(8, 0), tzinfo=timezone.utc),
        estado=estado,
    )


def test_es_cancelable_respects_rn05_boundary():
    assert FichaMedica.es_cancelable(2) is True
    assert FichaMedica.es_cancelable(5) is True
    assert FichaMedica.es_cancelable(1) is False
    assert FichaMedica.es_cancelable(0) is False


def test_domain_cancelar_raises_when_too_close_or_invalid_state():
    token = _make_token(uuid.uuid4(), str(uuid.uuid4()), 2)
    with pytest.raises(CancelacionExtemporaneaError):
        token.cancelar(posicion_actual_cola=1)

    attending = _make_token(uuid.uuid4(), str(uuid.uuid4()), 5, estado=EstadoFicha.ATENDIENDO)
    with pytest.raises(TokenEstadoInvalidoError):
        attending.cancelar(posicion_actual_cola=4)


def test_cancel_use_case_success_updates_state_broadcasts_and_triggers_alert():
    repo = _MemTokenRepo()
    uow = _DummyUoW()
    notifier = _SpyNotifier()
    push = _SpyPush()
    alerts_handler = CheckProximityAlertsHandler(
        uow=uow, token_repo=repo, push_service=push, device_lookup=_FixedDeviceLookup()
    )
    service_id = str(uuid.uuid4())
    p1, p2, p3, p4 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    t1 = _make_token(p1, service_id, 1)
    t2 = _make_token(p2, service_id, 2)
    t3 = _make_token(p3, service_id, 3)
    t4 = _make_token(p4, service_id, 4)
    t4.umbral_alerta = 2  # Initially 3 ahead (t1, t2, t3); cancelling t3 drops ahead count to 2 -> triggers alert!
    for tok in (t1, t2, t3, t4):
        repo.save(tok)

    uc = CancelTokenUseCase(uow=uow, token_repo=repo, queue_notifier=notifier, alerts_handler=alerts_handler)
    result = uc.execute(token_id=t3.id, paciente_id=p3)

    assert result["status"] == "CANCELADA_POR_USUARIO"
    assert repo.find_by_id(t3.id).estado == EstadoFicha.CANCELADA_POR_USUARIO
    assert uow.committed is True
    assert len(notifier.events) == 1
    assert len(push.alerts) == 1
    assert push.alerts[0]["token_number"] == 4
    assert push.alerts[0]["tokens_remaining"] == 2
    assert repo.find_by_id(t4.id).alerta_enviada is True


def test_cancel_use_case_rejects_missing_and_foreign_token():
    repo = _MemTokenRepo()
    uow = _DummyUoW()
    uc = CancelTokenUseCase(uow=uow, token_repo=repo, queue_notifier=_SpyNotifier())

    with pytest.raises(TokenNoEncontradoError):
        uc.execute(token_id=uuid.uuid4(), paciente_id=uuid.uuid4())

    owner = uuid.uuid4()
    other = uuid.uuid4()
    tok = _make_token(owner, str(uuid.uuid4()), 4)
    repo.save(tok)
    with pytest.raises(TokenNoPerteneceAlUsuarioError):
        uc.execute(token_id=tok.id, paciente_id=other)

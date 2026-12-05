"""Unit tests for Proximity Alerts domain & use cases (CU-05 / B-004)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, datetime, time, timezone
from typing import Dict, List, Optional

import pytest

from src.features.appointments.application.configure_alert_use_case import (
    ConfigureAlertUseCase,
)
from src.features.appointments.application.handlers.check_alerts_handler import (
    CheckProximityAlertsHandler,
)
from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.exceptions import (
    FichaInactivaError,
    TokenModificationForbiddenError,
    UmbralAlertaInvalidoError,
)
from src.features.appointments.domain.models import EstadoFicha, FichaMedica
from src.features.appointments.domain.ports import (
    IDeviceLookupPort,
    IPushNotificationService,
    ITokenRepository,
    QueueSnapshot,
)


class _DummyUoW(IAppointmentUnitOfWork):
    def __enter__(self) -> _DummyUoW:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def commit(self) -> None:
        pass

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
        return QueueSnapshot(service_id=service_id, current_serving_number=0, total_tokens_issued=0, tokens_in_line=0)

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


class _SpyPush(IPushNotificationService):
    def __init__(self) -> None:
        self.sent: List[dict] = []

    async def send_proximity_alert(self, device_token: str, token_number: int, tokens_remaining: int) -> bool:
        self.sent.append({"device_token": device_token, "token_number": token_number, "tokens_remaining": tokens_remaining})
        return True

    async def send_push_notification(self, device_token: str, title: str, body: str, sound: str = "alert_sound.mp3") -> bool:
        return True


class _FixedDeviceLookup(IDeviceLookupPort):
    def get_device_token(self, paciente_id: uuid.UUID) -> Optional[str]:
        return f"android-{paciente_id}"


def _make_token(paciente_id: uuid.UUID, service_id: str, number: int, estado: EstadoFicha = EstadoFicha.EN_ESPERA) -> FichaMedica:
    return FichaMedica(
        paciente_id=paciente_id,
        service_id=service_id,
        doctor_id=uuid.uuid4(),
        target_date=date(2026, 6, 15),
        token_number=number,
        estimated_time=datetime.combine(date(2026, 6, 15), time(8, 0), tzinfo=timezone.utc),
        estado=estado,
    )


def test_configure_alert_domain_validates_allowed_thresholds_and_active_state():
    tok = _make_token(uuid.uuid4(), str(uuid.uuid4()), 6)
    for valid in (2, 3, 5):
        tok_copy = _make_token(tok.paciente_id, tok.service_id, 6)
        assert tok_copy.configurar_alerta(valid, current_position=6) is False
        assert tok_copy.umbral_alerta == valid

    with pytest.raises(UmbralAlertaInvalidoError):
        tok.configurar_alerta(1, current_position=5)
    with pytest.raises(UmbralAlertaInvalidoError):
        tok.configurar_alerta(4, current_position=5)

    inactive = _make_token(uuid.uuid4(), str(uuid.uuid4()), 6, estado=EstadoFicha.ATENDIDO)
    with pytest.raises(FichaInactivaError):
        inactive.configurar_alerta(3, current_position=1)


def test_evaluar_disparo_alerta_is_idempotent():
    tok = _make_token(uuid.uuid4(), str(uuid.uuid4()), 4)
    triggered_now = tok.configurar_alerta(3, current_position=3)
    assert triggered_now is True
    assert tok.alerta_enviada is True
    assert tok.evaluar_disparo_alerta(current_position=2) is False


def test_configure_alert_use_case_dispatches_immediately_or_queues():
    repo = _MemTokenRepo()
    push = _SpyPush()
    uc = ConfigureAlertUseCase(_DummyUoW(), repo, push, _FixedDeviceLookup())
    service_id = str(uuid.uuid4())

    p1, p2, p3, p6 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    t1 = _make_token(p1, service_id, 1)
    t2 = _make_token(p2, service_id, 2)
    t3 = _make_token(p3, service_id, 3)  # 2 ahead
    t6 = _make_token(p6, service_id, 6)  # 3 ahead (since 1, 2, 3 are waiting)
    for t in (t1, t2, t3, t6):
        repo.save(t)

    # t6 configures threshold 2 -> 3 ahead (> 2), so CONFIGURED without push yet
    res_configured = asyncio.run(uc.execute(token_id=t6.id, paciente_id=p6, threshold_tokens=2))
    assert res_configured["alert_status"] == "CONFIGURED"
    assert len(push.sent) == 0

    # t3 configures threshold 5 -> 2 ahead (<= 5), so DISPATCHED_IMMEDIATELY
    res_immediate = asyncio.run(uc.execute(token_id=t3.id, paciente_id=p3, threshold_tokens=5))
    assert res_immediate["alert_status"] == "DISPATCHED_IMMEDIATELY"
    assert len(push.sent) == 1
    assert repo.find_by_id(t3.id).alerta_enviada is True

    with pytest.raises(TokenModificationForbiddenError):
        asyncio.run(uc.execute(token_id=t6.id, paciente_id=uuid.uuid4(), threshold_tokens=3))

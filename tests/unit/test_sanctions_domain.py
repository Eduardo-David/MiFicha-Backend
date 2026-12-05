"""Unit tests for Automatic Sanctions Processor & Status Query (CU-08 / B-007)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from src.features.appointments.application.get_sanction_status_use_case import (
    GetSanctionStatusUseCase,
)
from src.features.appointments.application.handlers.apply_sanction_handler import (
    ApplySanctionHandler,
)
from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.events import InasistenciaRegistradaEvent
from src.features.appointments.domain.models import SancionPaciente
from src.features.appointments.domain.ports import (
    IDeviceLookupPort,
    IPushNotificationService,
    ISanctionRepository,
)


class _DummyUoW(IAppointmentUnitOfWork):
    def __init__(self) -> None:
        self.commits = 0

    def __enter__(self) -> _DummyUoW:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        pass


class _MemSanctionRepo(ISanctionRepository):
    def __init__(self) -> None:
        self.sanctions: Dict[uuid.UUID, SancionPaciente] = {}

    def find_active_for_patient(
        self,
        paciente_id: uuid.UUID,
        current_time: Optional[datetime] = None,
    ) -> Optional[SancionPaciente]:
        active = [
            s
            for s in self.sanctions.values()
            if s.paciente_id == paciente_id and s.esta_activa(current_time)
        ]
        if not active:
            return None
        return max(active, key=lambda s: s.expires_at)

    def find_by_id(self, sanction_id: uuid.UUID) -> Optional[SancionPaciente]:
        return self.sanctions.get(sanction_id)

    def find_by_appointment_id(self, appointment_id: uuid.UUID) -> Optional[SancionPaciente]:
        for s in self.sanctions.values():
            if s.appointment_id == appointment_id:
                return s
        return None

    def save(self, sanction: SancionPaciente) -> None:
        self.sanctions[sanction.id] = sanction


class _SpyPush(IPushNotificationService):
    def __init__(self) -> None:
        self.notifications: List[dict] = []

    async def send_proximity_alert(self, device_token: str, token_number: int, tokens_remaining: int) -> bool:
        return True

    async def send_push_notification(self, device_token: str, title: str, body: str, sound: str = "alert_sound.mp3") -> bool:
        self.notifications.append({"device_token": device_token, "title": title, "body": body, "sound": sound})
        return True


class _DeviceLookup(IDeviceLookupPort):
    def get_device_token(self, paciente_id: uuid.UUID) -> Optional[str]:
        return f"android-{paciente_id}"


def test_clean_account_receives_48h_sanction_and_push_notification():
    repo = _MemSanctionRepo()
    push = _SpyPush()
    uow = _DummyUoW()
    handler = ApplySanctionHandler(uow, repo, push, _DeviceLookup())
    patient_id = uuid.uuid4()
    app_100 = uuid.uuid4()
    ts = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)

    created = asyncio.run(
        handler.handle(InasistenciaRegistradaEvent(paciente_id=patient_id, appointment_id=app_100, timestamp=ts))
    )

    assert created is not None
    assert created.start_time == ts
    assert created.expires_at == datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)
    assert len(push.notifications) == 1
    assert push.notifications[0]["title"] == "Cuenta Suspendida por Inasistencia"
    assert push.notifications[0]["sound"] == "alert_sound.mp3"


def test_additive_extension_and_idempotent_redelivery():
    repo = _MemSanctionRepo()
    push = _SpyPush()
    handler = ApplySanctionHandler(_DummyUoW(), repo, push, _DeviceLookup())
    patient_id = uuid.uuid4()
    app_100 = uuid.uuid4()
    app_101 = uuid.uuid4()
    t1 = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)

    asyncio.run(handler.handle(InasistenciaRegistradaEvent(paciente_id=patient_id, appointment_id=app_100, timestamp=t1)))
    extended = asyncio.run(handler.handle(InasistenciaRegistradaEvent(paciente_id=patient_id, appointment_id=app_101, timestamp=t2)))

    assert extended is not None
    assert extended.start_time == t1
    assert extended.expires_at == datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc)
    assert len(push.notifications) == 2

    # Idempotent re-delivery of APP-100 or APP-101 is ignored cleanly
    dup1 = asyncio.run(handler.handle(InasistenciaRegistradaEvent(paciente_id=patient_id, appointment_id=app_100, timestamp=t1)))
    dup2 = asyncio.run(handler.handle(InasistenciaRegistradaEvent(paciente_id=patient_id, appointment_id=app_101, timestamp=t2)))
    assert dup1 is None
    assert dup2 is None
    assert len(push.notifications) == 2


def test_get_sanction_status_use_case():
    repo = _MemSanctionRepo()
    uc = GetSanctionStatusUseCase(repo)
    patient_id = uuid.uuid4()
    now = datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)

    clean = uc.execute(patient_id, current_time=now)
    assert clean == {
        "has_active_sanction": False,
        "sanction_id": None,
        "start_time": None,
        "expires_at": None,
        "remaining_hours": 0.0,
        "can_appeal": False,
    }

    sanction = SancionPaciente(
        paciente_id=patient_id,
        appointment_id=uuid.uuid4(),
        start_time=now - timedelta(hours=24),
        expires_at=now + timedelta(hours=24),
    )
    repo.save(sanction)

    active = uc.execute(patient_id, current_time=now)
    assert active["has_active_sanction"] is True
    assert active["sanction_id"] == sanction.id
    assert active["remaining_hours"] == 24.0
    assert active["can_appeal"] is True

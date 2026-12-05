"""Unit tests for Admin Appeal Resolution & Sanction Revocation (CU-10 / B-009)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import pytest

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.application.resolve_appeal_use_case import (
    ListPendingAppealsUseCase,
    ResolveAppealUseCase,
)
from src.features.appointments.domain.exceptions import (
    AppealAlreadyResolvedError,
    AppealNotFoundError,
    RejectionReasonRequiredError,
)
from src.features.appointments.domain.models import (
    EstadoImpugnacion,
    ImpugnacionSancion,
    SancionPaciente,
)
from src.features.appointments.domain.ports import (
    IAppealRepository,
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

    def find_active_for_patient(self, paciente_id: uuid.UUID, current_time=None) -> Optional[SancionPaciente]:
        return next((s for s in self.sanctions.values() if s.paciente_id == paciente_id and s.esta_activa(current_time)), None)

    def find_by_id(self, sanction_id: uuid.UUID) -> Optional[SancionPaciente]:
        return self.sanctions.get(sanction_id)

    def find_by_appointment_id(self, appointment_id: uuid.UUID) -> Optional[SancionPaciente]:
        return None

    def save(self, sanction: SancionPaciente) -> None:
        self.sanctions[sanction.id] = sanction


class _MemAppealRepo(IAppealRepository):
    def __init__(self) -> None:
        self.appeals: Dict[uuid.UUID, ImpugnacionSancion] = {}

    def save(self, appeal: ImpugnacionSancion) -> None:
        self.appeals[appeal.id] = appeal

    def find_by_id(self, appeal_id: uuid.UUID) -> Optional[ImpugnacionSancion]:
        return self.appeals.get(appeal_id)

    def find_pending_by_sanction(self, sancion_id: uuid.UUID) -> Optional[ImpugnacionSancion]:
        return next((a for a in self.appeals.values() if a.sancion_id == sancion_id and a.estado == EstadoImpugnacion.PENDIENTE_DE_REVISION), None)

    def list_pending(self) -> List[ImpugnacionSancion]:
        return [a for a in self.appeals.values() if a.estado == EstadoImpugnacion.PENDIENTE_DE_REVISION]


class _SpyPush(IPushNotificationService):
    def __init__(self) -> None:
        self.sent: List[dict] = []

    async def send_proximity_alert(self, device_token: str, token_number: int, tokens_remaining: int) -> bool:
        return True

    async def send_push_notification(self, device_token: str, title: str, body: str, sound: str = "alert_sound.mp3") -> bool:
        self.sent.append({"device_token": device_token, "title": title, "body": body})
        return True


class _DeviceLookup(IDeviceLookupPort):
    def get_device_token(self, paciente_id: uuid.UUID) -> Optional[str]:
        return f"android-{paciente_id}"


def test_resolve_approve_revokes_sanction_and_guards_double_resolution():
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    sanc_repo = _MemSanctionRepo()
    appeal_repo = _MemAppealRepo()
    push = _SpyPush()
    uow = _DummyUoW()

    patient_id = uuid.uuid4()
    sanction = SancionPaciente(
        paciente_id=patient_id,
        appointment_id=uuid.uuid4(),
        start_time=now - timedelta(hours=2),
        expires_at=now + timedelta(hours=46),
    )
    sanc_repo.save(sanction)
    appeal = ImpugnacionSancion.crear(
        sancion_id=sanction.id,
        paciente_id=patient_id,
        motivo="Hospitalization receipt proof",
        evidencia_url="/media/appeals/proof.pdf",
    )
    appeal_repo.save(appeal)

    pending = ListPendingAppealsUseCase(appeal_repo).execute()
    assert len(pending) == 1

    uc = ResolveAppealUseCase(uow, appeal_repo, sanc_repo, push, _DeviceLookup())
    res = asyncio.run(uc.execute(appeal.id, decision="APPROVED", current_time=now))
    assert res["status"] == "APPROVED"
    assert res["sanction_cleared"] is True
    assert appeal_repo.find_by_id(appeal.id).estado == EstadoImpugnacion.APROBADA
    assert sanc_repo.find_by_id(sanction.id).is_active is False
    assert sanc_repo.find_by_id(sanction.id).expires_at == now
    assert len(push.sent) == 1
    assert "reactivada exitosamente" in push.sent[0]["body"]

    with pytest.raises(AppealAlreadyResolvedError):
        asyncio.run(uc.execute(appeal.id, decision="APPROVED", current_time=now))

    with pytest.raises(AppealNotFoundError):
        asyncio.run(uc.execute(uuid.uuid4(), decision="APPROVED", current_time=now))


def test_resolve_reject_requires_reason_and_keeps_sanction_active():
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    sanc_repo = _MemSanctionRepo()
    appeal_repo = _MemAppealRepo()
    push = _SpyPush()

    patient_id = uuid.uuid4()
    sanction = SancionPaciente(
        paciente_id=patient_id,
        appointment_id=uuid.uuid4(),
        start_time=now - timedelta(hours=2),
        expires_at=now + timedelta(hours=46),
    )
    sanc_repo.save(sanction)
    appeal = ImpugnacionSancion.crear(
        sancion_id=sanction.id,
        paciente_id=patient_id,
        motivo="Medical receipt dated earlier",
        evidencia_url="/media/appeals/proof.jpg",
    )
    appeal_repo.save(appeal)

    uc = ResolveAppealUseCase(_DummyUoW(), appeal_repo, sanc_repo, push, _DeviceLookup())
    with pytest.raises(RejectionReasonRequiredError):
        asyncio.run(uc.execute(appeal.id, decision="REJECTED", rejection_reason="short", current_time=now))

    reason = "El certificado médico no coincide con la fecha de la cita"
    res = asyncio.run(uc.execute(appeal.id, decision="REJECTED", rejection_reason=reason, current_time=now))
    assert res["status"] == "RECHAZADA" or res["status"] == "REJECTED"
    assert res["sanction_cleared"] is False
    assert appeal_repo.find_by_id(appeal.id).estado == EstadoImpugnacion.RECHAZADA
    assert appeal_repo.find_by_id(appeal.id).motivo_rechazo == reason
    assert sanc_repo.find_by_id(sanction.id).esta_activa(now) is True
    assert reason in push.sent[0]["body"]

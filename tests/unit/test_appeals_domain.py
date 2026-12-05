"""Unit tests for Sanction Appeal Submission & Media Storage (CU-09 / B-008)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.application.submit_appeal_use_case import (
    SubmitAppealUseCase,
)
from src.features.appointments.data.media_storage import LocalStorageService
from src.features.appointments.domain.exceptions import (
    AppointmentValidationError,
    FaltaEvidenciaDocumentalError,
    FormatoEvidenciaInvalidoError,
    ImpugnacionDuplicadaError,
    SanctionAppealForbiddenError,
    SancionNoImpugnableError,
)
from src.features.appointments.domain.models import (
    EstadoImpugnacion,
    ImpugnacionSancion,
    SancionPaciente,
)
from src.features.appointments.domain.ports import (
    IAppealRepository,
    ISanctionRepository,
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


class _MemSanctionRepo(ISanctionRepository):
    def __init__(self) -> None:
        self.sanctions: Dict[uuid.UUID, SancionPaciente] = {}

    def find_active_for_patient(self, paciente_id: uuid.UUID, current_time=None) -> Optional[SancionPaciente]:
        return None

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
        for appeal in self.appeals.values():
            if appeal.sancion_id == sancion_id and appeal.estado == EstadoImpugnacion.PENDIENTE_DE_REVISION:
                return appeal
        return None

    def list_pending(self) -> List[ImpugnacionSancion]:
        return [a for a in self.appeals.values() if a.estado == EstadoImpugnacion.PENDIENTE_DE_REVISION]


def test_impugnacion_crear_validates_rn08_and_motivo():
    with pytest.raises(FaltaEvidenciaDocumentalError):
        ImpugnacionSancion.crear(
            sancion_id=uuid.uuid4(),
            paciente_id=uuid.uuid4(),
            motivo="Emergency certificate attached",
            evidencia_url="   ",
        )

    with pytest.raises(AppointmentValidationError):
        ImpugnacionSancion.crear(
            sancion_id=uuid.uuid4(),
            paciente_id=uuid.uuid4(),
            motivo="short",
            evidencia_url="/media/appeals/doc.jpg",
        )


def test_submit_appeal_use_case_and_local_storage(tmp_path: Path):
    sanc_repo = _MemSanctionRepo()
    appeal_repo = _MemAppealRepo()
    storage = LocalStorageService(base_dir=tmp_path)
    uow = _DummyUoW()
    uc = SubmitAppealUseCase(uow, sanc_repo, appeal_repo, storage)

    now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    patient_id = uuid.uuid4()
    other_id = uuid.uuid4()
    sanction = SancionPaciente(
        paciente_id=patient_id,
        appointment_id=uuid.uuid4(),
        start_time=now - timedelta(hours=1),
        expires_at=now + timedelta(hours=47),
    )
    sanc_repo.save(sanction)

    # Rejects missing evidence
    with pytest.raises(FaltaEvidenciaDocumentalError):
        uc.execute(sanction.id, patient_id, "Medical emergency certificate", b"", "note.jpg", "image/jpeg", current_time=now)

    # Rejects wrong file format
    with pytest.raises(FormatoEvidenciaInvalidoError):
        uc.execute(sanction.id, patient_id, "Medical emergency certificate", b"exe", "bad.exe", "application/octet-stream", current_time=now)

    # Rejects other user
    with pytest.raises(SanctionAppealForbiddenError):
        uc.execute(sanction.id, other_id, "Medical emergency certificate", b"img", "note.jpg", "image/jpeg", current_time=now)

    # Happy path persists file and appeal while sanction remains active
    res = uc.execute(sanction.id, patient_id, "Medical emergency certificate", b"jpeg-bytes", "note.jpg", "image/jpeg", current_time=now)
    assert res["status"] == "PENDIENTE_DE_REVISION"
    assert res["evidence_url"].startswith("/media/appeals/")
    assert len(list(tmp_path.iterdir())) == 1
    assert sanc_repo.find_by_id(sanction.id).esta_activa(now) is True

    # Duplicate pending appeal raises ImpugnacionDuplicadaError
    with pytest.raises(ImpugnacionDuplicadaError):
        uc.execute(sanction.id, patient_id, "Second appeal attempt here", b"jpeg-bytes", "note2.jpg", "image/jpeg", current_time=now)

    # Inactive sanction raises SancionNoImpugnableError
    sanction.is_active = False
    with pytest.raises(SancionNoImpugnableError):
        uc.execute(sanction.id, patient_id, "Inactive sanction attempt", b"jpeg-bytes", "note3.jpg", "image/jpeg", current_time=now)

"""Sanction Appeal Submission Use Case (CU-09 / B-008)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.domain.exceptions import (
    AppointmentValidationError,
    FaltaEvidenciaDocumentalError,
    ImpugnacionDuplicadaError,
    SanctionAppealForbiddenError,
    SancionNoImpugnableError,
)
from src.features.appointments.domain.models import ImpugnacionSancion
from src.features.appointments.domain.ports import (
    IAppealRepository,
    IMediaStorageService,
    ISanctionRepository,
)


class SubmitAppealUseCase:
    """Submit a formal sanction appeal with mandatory documentary evidence (RN-08)."""

    def __init__(
        self,
        uow: IAppointmentUnitOfWork,
        sanction_repo: ISanctionRepository,
        appeal_repo: IAppealRepository,
        media_storage: IMediaStorageService,
    ) -> None:
        self.uow = uow
        self.sanction_repo = sanction_repo
        self.appeal_repo = appeal_repo
        self.media_storage = media_storage

    def execute(
        self,
        sanction_id: uuid.UUID,
        paciente_id: uuid.UUID,
        motivo: str,
        file_content: Optional[bytes],
        filename: str,
        content_type: str,
        current_time: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Validate evidence, sanction ownership/activity, and store pending appeal."""
        sanction = self.sanction_repo.find_by_id(sanction_id)
        if sanction is None:
            raise SancionNoImpugnableError()

        if sanction.paciente_id != paciente_id:
            raise SanctionAppealForbiddenError()

        if not sanction.esta_activa(current_time):
            raise SancionNoImpugnableError()

        if not file_content:
            raise FaltaEvidenciaDocumentalError()

        clean_motivo = motivo.strip() if isinstance(motivo, str) else ""
        if len(clean_motivo) < 10:
            raise AppointmentValidationError(
                "El motivo de la impugnación debe tener al menos 10 caracteres"
            )

        if self.appeal_repo.find_pending_by_sanction(sanction_id) is not None:
            raise ImpugnacionDuplicadaError()

        evidencia_url = self.media_storage.save_file(
            file_content=file_content,
            filename=filename,
            content_type=content_type,
        )
        appeal = ImpugnacionSancion.crear(
            sancion_id=sanction_id,
            paciente_id=paciente_id,
            motivo=clean_motivo,
            evidencia_url=evidencia_url,
            created_at=current_time,
        )

        with self.uow:
            self.appeal_repo.save(appeal)
            self.uow.commit()

        return {
            "message": (
                "Su solicitud de impugnación fue enviada exitosamente y "
                "será evaluada por el administrador."
            ),
            "appeal_id": appeal.id,
            "sanction_id": appeal.sancion_id,
            "evidence_url": appeal.evidencia_url,
            "status": appeal.estado.value,
        }

"""FastAPI admin router for Sanction Appeals (/api/v1/admin/appeals)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from src.core.security import require_roles
from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.application.resolve_appeal_use_case import (
    ListAppealHistoryUseCase,
    ListPendingAppealsUseCase,
    ResolveAppealUseCase,
)
from src.features.appointments.domain.exceptions import (
    AppealAlreadyResolvedError,
    AppealNotFoundError,
    AppointmentValidationError,
    RejectionReasonRequiredError,
)
from src.features.appointments.domain.models import DecisionImpugnacion, EstadoImpugnacion
from src.features.appointments.domain.ports import (
    IAppealRepository,
    IDeviceLookupPort,
    IPushNotificationService,
    ISanctionRepository,
)
from src.features.appointments.presentation.routes import (
    get_appeal_repository,
    get_appointment_uow,
    get_device_lookup,
    get_push_notification_service,
    get_sanction_repository,
)
from src.features.users.domain.models import User

admin_appeals_router = APIRouter()
require_admin_appeal_reviewer = require_roles(
    "admin",
    detail="No tiene privilegios de Administrador para resolver esta solicitud",
)


class PendingAppealItem(BaseModel):
    """Summary schema for an appeal awaiting administrator review (CU-10)."""

    appeal_id: uuid.UUID
    sancion_id: uuid.UUID
    paciente_id: uuid.UUID
    paciente_nombre: Optional[str] = None
    motivo: str
    evidencia_url: str
    estado: str
    created_at: datetime


class AppealHistoryItem(PendingAppealItem):
    resolved_at: Optional[datetime]
    motivo_rechazo: Optional[str]


AppealFilter = Literal["PENDIENTE", "PENDIENTE_DE_REVISION", "APROBADA", "RECHAZADA", "TODAS"]


@admin_appeals_router.get("", response_model=List[AppealHistoryItem])
def list_appeals(
    estado: AppealFilter = "TODAS",
    _admin: User = Depends(require_admin_appeal_reviewer),
    appeal_repo: IAppealRepository = Depends(get_appeal_repository),
) -> List[AppealHistoryItem]:
    if estado == "PENDIENTE":
        estado = "PENDIENTE_DE_REVISION"
    state = None if estado == "TODAS" else EstadoImpugnacion(estado)
    return [AppealHistoryItem(**item) for item in ListAppealHistoryUseCase(appeal_repo).execute(state)]


class ResolveAppealRequest(BaseModel):
    """Decision payload submitted by administrator to resolve a sanction appeal."""

    decision: DecisionImpugnacion
    rejection_reason: Optional[str] = None


class ResolveAppealResponse(BaseModel):
    """Response payload confirming appeal resolution outcome."""

    message: str
    appeal_id: uuid.UUID
    status: str
    sanction_cleared: bool


def get_list_pending_appeals_use_case(
    appeal_repo: IAppealRepository = Depends(get_appeal_repository),
) -> ListPendingAppealsUseCase:
    return ListPendingAppealsUseCase(appeal_repo=appeal_repo)


def get_resolve_appeal_use_case(
    uow: IAppointmentUnitOfWork = Depends(get_appointment_uow),
    appeal_repo: IAppealRepository = Depends(get_appeal_repository),
    sanction_repo: ISanctionRepository = Depends(get_sanction_repository),
    push_service: IPushNotificationService = Depends(get_push_notification_service),
    device_lookup: IDeviceLookupPort = Depends(get_device_lookup),
) -> ResolveAppealUseCase:
    return ResolveAppealUseCase(
        uow=uow,
        appeal_repo=appeal_repo,
        sanction_repo=sanction_repo,
        push_service=push_service,
        device_lookup=device_lookup,
    )


@admin_appeals_router.get(
    "/pending",
    response_model=List[PendingAppealItem],
    status_code=status.HTTP_200_OK,
)
def list_pending_appeals(
    _admin: User = Depends(require_admin_appeal_reviewer),
    use_case: ListPendingAppealsUseCase = Depends(get_list_pending_appeals_use_case),
) -> List[PendingAppealItem]:
    """Return all sanction appeals in PENDIENTE_DE_REVISION state."""
    return [PendingAppealItem(**item) for item in use_case.execute()]


@admin_appeals_router.post(
    "/{appeal_id}/resolve",
    response_model=ResolveAppealResponse,
    status_code=status.HTTP_200_OK,
)
async def resolve_appeal(
    appeal_id: uuid.UUID,
    request: ResolveAppealRequest,
    _admin: User = Depends(require_admin_appeal_reviewer),
    use_case: ResolveAppealUseCase = Depends(get_resolve_appeal_use_case),
) -> ResolveAppealResponse:
    """Approve (revoke active sanction atomically) or reject a sanction appeal."""
    try:
        result = await use_case.execute(
            appeal_id=appeal_id,
            decision=request.decision.value,
            rejection_reason=request.rejection_reason,
        )
        return ResolveAppealResponse(**result)
    except AppealNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except AppealAlreadyResolvedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except (RejectionReasonRequiredError, AppointmentValidationError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

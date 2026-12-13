#src/features/appointments/presentation/routes.py
"""FastAPI HTTP and WebSocket routers for Medical Appointments (/api/v1/appointments)."""

from __future__ import annotations
from sqlalchemy import select
from sqlmodel import select

import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Awaitable, Callable, List, Optional, TypeVar

from src.features.appointments.data.models import FichaMedicaDB
from src.features.appointments.domain.models import EstadoFicha
from src.features.appointments.data.repositories import (
    SqlAlchemyAppealRepository,
    SqlAlchemyAppointmentUnitOfWork,
    SqlAlchemySanctionRepository,
    SqlAlchemyTokenRepository,
)




from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import BaseModel
from sqlmodel import Session

from src.core.database import get_session
from src.core.security import get_current_user, require_doctor
from src.features.appointments.application.cancel_token_use_case import (
    CancelTokenUseCase,
)
from src.features.appointments.application.configure_alert_use_case import (
    ConfigureAlertUseCase,
)
from src.features.appointments.application.consultation_flow_use_case import (
    ConsultationFlowUseCase,
)
from src.features.appointments.application.get_sanction_status_use_case import (
    GetSanctionStatusUseCase,
)
from src.features.appointments.application.handlers.apply_sanction_handler import (
    ApplySanctionHandler,
    InProcessAbsenceEventPublisher,
)
from src.features.appointments.application.handlers.check_alerts_handler import (
    CheckProximityAlertsHandler,
)
from src.features.appointments.application.ports import (
    IAppointmentUnitOfWork,
    IScheduleQuotaProvider,
)
from src.features.appointments.application.reserve_token_use_case import (
    GetQueueStatusUseCase,
    ReserveTokenUseCase,
)
from src.features.appointments.application.submit_appeal_use_case import (
    SubmitAppealUseCase,
)
from src.features.appointments.data.media_storage import (
    MAX_APPEAL_FILE_BYTES,
    build_media_storage_service,
)
from src.features.appointments.data.push_notifier import (
    MockPushNotificationService,
    SqlAlchemyDeviceLookup,
)
from src.features.appointments.data.repositories import (
    SqlAlchemyAppealRepository,
    SqlAlchemyAppointmentUnitOfWork,
    SqlAlchemySanctionRepository,
    SqlAlchemyTokenRepository,
)
from src.features.appointments.data.schedule_provider import (
    DatedScheduleQuotaProvider,
)
from src.features.appointments.data.websocket_notifier import WebSocketQueueNotifier
from src.features.appointments.domain.exceptions import (
    AppointmentValidationError,
    CancelacionExtemporaneaError,
    CallOutsideScheduleError,
    ConsultationForbiddenError,
    CuposAgotadosError,
    DoctorNoDisponibleError,
    FaltaEvidenciaDocumentalError,
    FichaActivaDuplicadaError,
    FichaInactivaError,
    EvidenciaDemasiadoGrandeError,
    HorarioFechaNoDisponibleError,
    ImpugnacionDuplicadaError,
    PacienteSancionadoError,
    SanctionAppealForbiddenError,
    SancionNoImpugnableError,
    ServicioNoDisponibleError,
    TokenEstadoInvalidoError,
    TokenModificationForbiddenError,
    TokenNoEncontradoError,
    TokenNoPerteneceAlUsuarioError,
    ToleranciaNoExpiradaError,
    TransicionEstadoInvalidaError,
    UmbralAlertaInvalidoError,
)
from src.features.appointments.domain.ports import (
    IAbsenceEventPublisher,
    IAppealRepository,
    IDeviceLookupPort,
    IMediaStorageService,
    IPushNotificationService,
    IQueueNotifier,
    ISanctionRepository,
    ITokenRepository,
)
from src.features.services.data.dated_schedules import DatedSchedules
from src.features.services.domain.models import Shift
from src.features.services.domain.ports import IScheduleRepository, IServiceRepository
from src.features.services.presentation.routes import get_service_repository
from src.features.services.presentation.schedules_routes import get_schedule_repository
from src.features.users.domain.models import User
from src.features.users.domain.ports import IUserRepository
from src.features.users.presentation.routes import get_user_repository

appointments_router = APIRouter()
_HOSPITAL_TIMEZONE = timezone(timedelta(hours=-4))
_ws_queue_notifier = WebSocketQueueNotifier()
_push_notification_service = MockPushNotificationService()
_media_storage_service = build_media_storage_service()


class TokenReservationRequest(BaseModel):
    """Schema for requesting a medical appointment token."""

    service_id: uuid.UUID
    doctor_id: uuid.UUID
    target_date: date
    turno: Optional[Shift] = None
    schedule_id: Optional[uuid.UUID] = None


class TokenReservationResponse(BaseModel):
    """Schema returned upon successful sequential token issuance."""

    id: uuid.UUID
    token_number: int
    estimated_time: datetime
    tokens_ahead: int
    service_name: str
    status: str
    target_date: date
    schedule_id: Optional[str] = None
    turno: Optional[Shift] = None
    reagendado: bool = False


class DoctorTokenResponse(BaseModel):
    token_id: uuid.UUID
    token_number: int
    status: EstadoFicha
    target_date: date
    estimated_time: datetime
    patient_name: Optional[str]
    identity_card: Optional[str]
    phone: Optional[str]
    created_at: datetime
    called_at: Optional[datetime]
    tolerance_expires_at: Optional[datetime]
    completed_at: Optional[datetime]
    doctor_id: uuid.UUID
    schedule_id: Optional[str] = None
    turno: Optional[Shift] = None
    reagendado: bool = False
    rescheduled_at: Optional[datetime] = None


class QueueStatusResponse(BaseModel):
    """Schema representing live queue status for a service and date."""

    service_id: str
    current_serving_number: int
    total_tokens_issued: int
    tokens_in_line: int
    estimated_wait_minutes: int


class FichaMedicaResponse(BaseModel):
    """Schema representing a medical token for the patient's 'Mis Fichas' view."""
    
    id: uuid.UUID
    token_number: int
    estimated_time: Optional[datetime] = None
    estado: str
    doctor_name: Optional[str] = None
    hora_atencion: Optional[datetime] = None
    turno: str
    consultorio: Optional[str] = None
    doctor_id: uuid.UUID
    target_date: date
    schedule_id: Optional[str] = None
    reagendado: bool = False
    rescheduled_at: Optional[datetime] = None


class CancelTokenResponse(BaseModel):
    """Schema returned upon voluntary token cancellation (CU-04)."""

    message: str
    token_id: uuid.UUID
    status: str


class SetProximityAlertRequest(BaseModel):
    """Schema for configuring a token proximity alert threshold (CU-05)."""

    threshold_tokens: int


class SetProximityAlertResponse(BaseModel):
    """Schema returned after configuring a token proximity alert."""

    message: str
    token_id: uuid.UUID
    threshold_tokens: int
    alert_status: str
    current_position: int


class CallTokenResponse(BaseModel):
    """Schema returned when a doctor calls the next waiting token (CU-07)."""

    token_id: uuid.UUID
    status: str
    called_at: datetime
    tolerance_expires_at: datetime


class CompleteTokenResponse(BaseModel):
    """Schema returned when a doctor completes a consultation (CU-07)."""

    token_id: uuid.UUID
    status: str
    completed_at: datetime


class MarkAbsentResponse(BaseModel):
    """Schema returned when marking a patient NO_ATENDIDO after tolerance (CU-07)."""

    token_id: uuid.UUID
    status: str
    event_emitted: str


class SanctionStatusResponse(BaseModel):
    """Schema representing the caller's active sanction status (CU-08)."""

    has_active_sanction: bool
    sanction_id: Optional[uuid.UUID] = None
    start_time: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    remaining_hours: float = 0.0
    can_appeal: bool = False


class SubmitAppealResponse(BaseModel):
    """Schema returned upon submitting a sanction appeal with evidence (CU-09)."""

    message: str
    appeal_id: uuid.UUID
    sanction_id: uuid.UUID
    evidence_url: str
    status: str


# Dependency Providers
def get_token_repository(
    session: Session = Depends(get_session),
) -> ITokenRepository:
    return SqlAlchemyTokenRepository(session)


def get_sanction_repository(
    session: Session = Depends(get_session),
) -> ISanctionRepository:
    return SqlAlchemySanctionRepository(session)


def get_appointment_uow(
    session: Session = Depends(get_session),
) -> IAppointmentUnitOfWork:
    return SqlAlchemyAppointmentUnitOfWork(session)


def get_queue_notifier() -> IQueueNotifier:
    return _ws_queue_notifier


def get_push_notification_service() -> IPushNotificationService:
    return _push_notification_service


def get_device_lookup(
    session: Session = Depends(get_session),
) -> IDeviceLookupPort:
    return SqlAlchemyDeviceLookup(session)


def get_schedule_quota_provider(
    schedule_repo: IScheduleRepository = Depends(get_schedule_repository),
    session: Session = Depends(get_session),
) -> IScheduleQuotaProvider:
    return DatedScheduleQuotaProvider(schedule_repo, DatedSchedules(session))


def get_alerts_handler(
    uow: IAppointmentUnitOfWork = Depends(get_appointment_uow),
    token_repo: ITokenRepository = Depends(get_token_repository),
    push_service: IPushNotificationService = Depends(get_push_notification_service),
    device_lookup: IDeviceLookupPort = Depends(get_device_lookup),
) -> CheckProximityAlertsHandler:
    return CheckProximityAlertsHandler(
        uow=uow,
        token_repo=token_repo,
        push_service=push_service,
        device_lookup=device_lookup,
    )


def get_cancel_token_use_case(
    uow: IAppointmentUnitOfWork = Depends(get_appointment_uow),
    token_repo: ITokenRepository = Depends(get_token_repository),
    queue_notifier: IQueueNotifier = Depends(get_queue_notifier),
    alerts_handler: CheckProximityAlertsHandler = Depends(get_alerts_handler),
) -> CancelTokenUseCase:
    return CancelTokenUseCase(
        uow=uow,
        token_repo=token_repo,
        queue_notifier=queue_notifier,
        alerts_handler=alerts_handler,
    )


def get_configure_alert_use_case(
    uow: IAppointmentUnitOfWork = Depends(get_appointment_uow),
    token_repo: ITokenRepository = Depends(get_token_repository),
    push_service: IPushNotificationService = Depends(get_push_notification_service),
    device_lookup: IDeviceLookupPort = Depends(get_device_lookup),
) -> ConfigureAlertUseCase:
    return ConfigureAlertUseCase(
        uow=uow,
        token_repo=token_repo,
        push_service=push_service,
        device_lookup=device_lookup,
    )


def get_reserve_token_use_case(
    uow: IAppointmentUnitOfWork = Depends(get_appointment_uow),
    token_repo: ITokenRepository = Depends(get_token_repository),
    sanction_repo: ISanctionRepository = Depends(get_sanction_repository),
    service_repo: IServiceRepository = Depends(get_service_repository),
    user_repo: IUserRepository = Depends(get_user_repository),
    queue_notifier: IQueueNotifier = Depends(get_queue_notifier),
    schedule_provider: IScheduleQuotaProvider = Depends(get_schedule_quota_provider),
) -> ReserveTokenUseCase:
    return ReserveTokenUseCase(
        uow=uow,
        token_repo=token_repo,
        sanction_repo=sanction_repo,
        service_repo=service_repo,
        user_repo=user_repo,
        queue_notifier=queue_notifier,
        schedule_provider=schedule_provider,
    )


def get_queue_status_use_case(
    token_repo: ITokenRepository = Depends(get_token_repository),
) -> GetQueueStatusUseCase:
    return GetQueueStatusUseCase(token_repo=token_repo)


def get_apply_sanction_handler(
    uow: IAppointmentUnitOfWork = Depends(get_appointment_uow),
    sanction_repo: ISanctionRepository = Depends(get_sanction_repository),
    push_service: IPushNotificationService = Depends(get_push_notification_service),
    device_lookup: IDeviceLookupPort = Depends(get_device_lookup),
) -> ApplySanctionHandler:
    return ApplySanctionHandler(
        uow=uow,
        sanction_repo=sanction_repo,
        push_service=push_service,
        device_lookup=device_lookup,
    )


def get_absence_event_publisher(
    handler: ApplySanctionHandler = Depends(get_apply_sanction_handler),
) -> IAbsenceEventPublisher:
    return InProcessAbsenceEventPublisher(handler=handler)


def get_consultation_flow_use_case(
    uow: IAppointmentUnitOfWork = Depends(get_appointment_uow),
    token_repo: ITokenRepository = Depends(get_token_repository),
    queue_notifier: IQueueNotifier = Depends(get_queue_notifier),
    absence_publisher: IAbsenceEventPublisher = Depends(get_absence_event_publisher),
    alerts_handler: CheckProximityAlertsHandler = Depends(get_alerts_handler),
) -> ConsultationFlowUseCase:
    return ConsultationFlowUseCase(
        uow=uow,
        token_repo=token_repo,
        queue_notifier=queue_notifier,
        absence_publisher=absence_publisher,
        alerts_handler=alerts_handler,
    )


def get_sanction_status_use_case(
    sanction_repo: ISanctionRepository = Depends(get_sanction_repository),
) -> GetSanctionStatusUseCase:
    return GetSanctionStatusUseCase(sanction_repo=sanction_repo)


def get_appeal_repository(
    session: Session = Depends(get_session),
) -> IAppealRepository:
    return SqlAlchemyAppealRepository(session)


def get_media_storage_service() -> IMediaStorageService:
    return _media_storage_service


def get_submit_appeal_use_case(
    uow: IAppointmentUnitOfWork = Depends(get_appointment_uow),
    sanction_repo: ISanctionRepository = Depends(get_sanction_repository),
    appeal_repo: IAppealRepository = Depends(get_appeal_repository),
    media_storage: IMediaStorageService = Depends(get_media_storage_service),
) -> SubmitAppealUseCase:
    return SubmitAppealUseCase(
        uow=uow,
        sanction_repo=sanction_repo,
        appeal_repo=appeal_repo,
        media_storage=media_storage,
    )


_TResponse = TypeVar("_TResponse")


async def _run_consultation_action(
    action: Callable[[], Awaitable[dict]],
    response_model: type[_TResponse],
) -> _TResponse:
    """Execute a doctor consultation transition and map domain errors consistently."""
    try:
        result = await action()
        return response_model(**result)
    except TokenNoEncontradoError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ConsultationForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ToleranciaNoExpiradaError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except (CallOutsideScheduleError, TransicionEstadoInvalidaError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@appointments_router.post(
    "/tokens",
    response_model=TokenReservationResponse,
    status_code=status.HTTP_201_CREATED,
)
def reserve_medical_token(
    request: TokenReservationRequest,
    current_user: User = Depends(get_current_user),
    use_case: ReserveTokenUseCase = Depends(get_reserve_token_use_case),
) -> TokenReservationResponse:
    """Reserve the next sequential medical token for an authenticated patient."""
    try:
        result = use_case.execute(
            paciente_id=current_user.id,
            service_id=request.service_id,
            doctor_id=request.doctor_id,
            target_date=request.target_date,
            turno=request.turno,
            schedule_id=str(request.schedule_id) if request.schedule_id else None,
        )
        return TokenReservationResponse(**result)
    except PacienteSancionadoError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        )
    except FichaActivaDuplicadaError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )
    except HorarioFechaNoDisponibleError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CuposAgotadosError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )
    except (ServicioNoDisponibleError, DoctorNoDisponibleError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        )


@appointments_router.post(
    "/tokens/{token_id}/cancel",
    response_model=CancelTokenResponse,
    status_code=status.HTTP_200_OK,
)
def cancel_medical_token(
    token_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    use_case: CancelTokenUseCase = Depends(get_cancel_token_use_case),
) -> CancelTokenResponse:
    """Voluntarily cancel a waiting token enforcing RN-05 advance notice."""
    try:
        result = use_case.execute(token_id=token_id, paciente_id=current_user.id)
        return CancelTokenResponse(**result)
    except TokenNoEncontradoError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except TokenNoPerteneceAlUsuarioError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except CancelacionExtemporaneaError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except TokenEstadoInvalidoError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@appointments_router.put(
    "/tokens/{token_id}/alert",
    response_model=SetProximityAlertResponse,
    status_code=status.HTTP_200_OK,
)
async def configure_proximity_alert(
    token_id: uuid.UUID,
    request: SetProximityAlertRequest,
    current_user: User = Depends(get_current_user),
    use_case: ConfigureAlertUseCase = Depends(get_configure_alert_use_case),
) -> SetProximityAlertResponse:
    """Configure a proximity alert threshold (2, 3, or 5) on an active token."""
    try:
        result = await use_case.execute(
            token_id=token_id,
            paciente_id=current_user.id,
            threshold_tokens=request.threshold_tokens,
        )
        return SetProximityAlertResponse(**result)
    except TokenNoEncontradoError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except TokenModificationForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except FichaInactivaError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except UmbralAlertaInvalidoError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        )


@appointments_router.post(
    "/tokens/{token_id}/call",
    response_model=CallTokenResponse,
    status_code=status.HTTP_200_OK,
)
async def call_medical_token(
    token_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    use_case: ConsultationFlowUseCase = Depends(get_consultation_flow_use_case),
) -> CallTokenResponse:
    """Doctor calls waiting patient and starts 10-minute tolerance window (CU-07)."""
    return await _run_consultation_action(
        lambda: use_case.call_patient(
            token_id=token_id,
            caller_id=current_user.id,
            caller_role=current_user.role,
        ),
        CallTokenResponse,
    )


@appointments_router.post(
    "/tokens/{token_id}/complete",
    response_model=CompleteTokenResponse,
    status_code=status.HTTP_200_OK,
)
async def complete_medical_consultation(
    token_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    use_case: ConsultationFlowUseCase = Depends(get_consultation_flow_use_case),
) -> CompleteTokenResponse:
    """Doctor marks an ATENDIENDO consultation as ATENDIDO (CU-07)."""
    return await _run_consultation_action(
        lambda: use_case.complete_consultation(
            token_id=token_id,
            caller_id=current_user.id,
            caller_role=current_user.role,
        ),
        CompleteTokenResponse,
    )


@appointments_router.post(
    "/tokens/{token_id}/absent",
    response_model=MarkAbsentResponse,
    status_code=status.HTTP_200_OK,
)
async def mark_token_absent(
    token_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    use_case: ConsultationFlowUseCase = Depends(get_consultation_flow_use_case),
) -> MarkAbsentResponse:
    """Mark patient NO_ATENDIDO after 10-minute tolerance and emit absence event (CU-07)."""
    return await _run_consultation_action(
        lambda: use_case.mark_absent(
            token_id=token_id,
            caller_id=current_user.id,
            caller_role=current_user.role,
        ),
        MarkAbsentResponse,
    )


@appointments_router.get(
    "/sanctions/my-status",
    response_model=SanctionStatusResponse,
    status_code=status.HTTP_200_OK,
)
def get_my_sanction_status(
    current_user: User = Depends(get_current_user),
    use_case: GetSanctionStatusUseCase = Depends(get_sanction_status_use_case),
) -> SanctionStatusResponse:
    """Return active non-attendance suspension status for authenticated user (CU-08)."""
    result = use_case.execute(paciente_id=current_user.id)
    return SanctionStatusResponse(**result)


@appointments_router.post(
    "/sanctions/{sanction_id}/appeals",
    response_model=SubmitAppealResponse,
    status_code=status.HTTP_201_CREATED,
)
async def submit_sanction_appeal(
    sanction_id: uuid.UUID,
    motivo: str = Form(...),
    file: Optional[UploadFile] = File(None),
    current_user: User = Depends(get_current_user),
    use_case: SubmitAppealUseCase = Depends(get_submit_appeal_use_case),
) -> SubmitAppealResponse:
    """Submit a formal appeal with mandatory documentary evidence (RN-08)."""
    file_bytes: Optional[bytes] = None
    filename = ""
    content_type = ""
    if file is not None:
        file_bytes = await file.read(MAX_APPEAL_FILE_BYTES + 1)
        filename = file.filename or ""
        content_type = file.content_type or ""

    try:
        if file_bytes is not None and len(file_bytes) > MAX_APPEAL_FILE_BYTES:
            raise EvidenciaDemasiadoGrandeError()
        result = use_case.execute(
            sanction_id=sanction_id,
            paciente_id=current_user.id,
            motivo=motivo,
            file_content=file_bytes,
            filename=filename,
            content_type=content_type,
        )
        return SubmitAppealResponse(**result)
    except SanctionAppealForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ImpugnacionDuplicadaError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except EvidenciaDemasiadoGrandeError as exc:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(exc))
    except (
        FaltaEvidenciaDocumentalError,
        SancionNoImpugnableError,
        AppointmentValidationError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@appointments_router.get("/doctor/tokens", response_model=List[DoctorTokenResponse])
def list_doctor_tokens(
    target_date: Optional[date] = Query(default=None, description="Defaults to today in Bolivia."),
    token_status: Optional[EstadoFicha] = Query(default=None, alias="status"),
    doctor: User = Depends(require_doctor),
    session: Session = Depends(get_session),
) -> List[DoctorTokenResponse]:
    """List the authenticated doctor's tokens for their assigned specialty."""
    if not doctor.especialidad_id:
        return []

    scheduled_date = target_date or datetime.now(_HOSPITAL_TIMEZONE).date()
    rows = SqlAlchemyTokenRepository(session).list_for_doctor(
        doctor_id=doctor.id,
        service_id=doctor.especialidad_id,
        target_date=scheduled_date,
        estado=token_status,
    )
    return [
        DoctorTokenResponse(
            token_id=token.id,
            token_number=token.token_number,
            status=token.estado,
            target_date=token.target_date,
            estimated_time=token.estimated_time,
            patient_name=patient_name,
            identity_card=identity_card,
            phone=phone,
            created_at=token.created_at,
            called_at=token.called_at,
            tolerance_expires_at=token.tolerance_expires_at,
            completed_at=token.completed_at,
            doctor_id=token.doctor_id,
            schedule_id=token.schedule_id,
            turno=token.turno,
            reagendado=token.reagendado,
            rescheduled_at=token.rescheduled_at,
        )
        for token, patient_name, identity_card, phone in rows
    ]


@appointments_router.get(
    "/queue-status",
    response_model=QueueStatusResponse,
    status_code=status.HTTP_200_OK,
)
def get_queue_status(
    service_id: uuid.UUID = Query(...),
    target_date: date = Query(...),
    _current_user: User = Depends(get_current_user),
    use_case: GetQueueStatusUseCase = Depends(get_queue_status_use_case),
) -> QueueStatusResponse:
    """Return live queue position and wait-time estimates."""
    result = use_case.execute(service_id=service_id, target_date=target_date)
    return QueueStatusResponse(**result)


@appointments_router.get(
    "/mi-fichas",
    response_model=List[FichaMedicaResponse],
    status_code=status.HTTP_200_OK,
)
def get_mi_fichas(
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> List[FichaMedicaResponse]:
    """Obtener las fichas médicas del paciente autenticado.

    Devuelve los datos de las fichas del paciente con la información
    básica para mostrar en la vista "Mis Fichas Médicas" de la app Flutter.
    """
    # Verificar que el usuario es paciente
    if current_user.role != "patient":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo los pacientes pueden acceder a esta información",
        )

    # Buscar todas las fichas del paciente
    statement = select(FichaMedicaDB).where(
        FichaMedicaDB.paciente_id == current_user.id
    )
    fichas_db = session.exec(statement).all()

    # Cargar información del doctor para cada ficha
    from src.features.users.data.repositories import SqlAlchemyUserRepository

    user_repo = SqlAlchemyUserRepository(session)

    results = []
    for ficha in fichas_db:
        doctor = user_repo.find_by_id(ficha.doctor_id)
        doctor_name = doctor.full_name if doctor else None
        turno = ficha.turno or calcular_turno(ficha.estimated_time)
        consultorio = doctor.consultorio if doctor else None

        results.append(
            FichaMedicaResponse(
                id=ficha.id,
                token_number=ficha.token_number,
                estimated_time=ficha.estimated_time,
                estado=ficha.estado,
                doctor_name=doctor_name,
                hora_atencion=ficha.estimated_time,
                turno=turno,
                consultorio=consultorio,
                doctor_id=ficha.doctor_id,
                target_date=ficha.target_date,
                schedule_id=ficha.schedule_id,
                reagendado=ficha.reagendado,
                rescheduled_at=ficha.rescheduled_at,
            )
        )

    return results


def calcular_turno(estimated_time: Optional[datetime]) -> str:
    """Determinar si el turno es de mañana o tarde basándose en la hora estimada.
    
    Si estimated_time es None, se asume mañana por defecto.
    """
    if estimated_time is None:
        return "MANANA"
    
    hour = estimated_time.hour
    if 12 <= hour < 18:
        return "TARDE"
    else:
        return "MANANA"


@appointments_router.websocket("/ws/queue/{service_id}")
async def websocket_queue_updates(
    websocket: WebSocket,
    service_id: str,
    notifier: IQueueNotifier = Depends(get_queue_notifier),
) -> None:
    """Subscribe to real-time QUEUE_UPDATED broadcasts for a medical service."""
    if not isinstance(notifier, WebSocketQueueNotifier):
        await websocket.accept()
        await websocket.close()
        return

    await notifier.connect(service_id=service_id, websocket=websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        notifier.disconnect(service_id=service_id, websocket=websocket)
    except Exception:
        notifier.disconnect(service_id=service_id, websocket=websocket)
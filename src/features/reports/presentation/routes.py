"""FastAPI admin router for Management Reports (/api/v1/admin/reports)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel
from sqlmodel import Session

from src.core.database import get_session
from src.core.security import require_roles
from src.features.reports.application.generate_reports_use_case import (
    GenerateReportsUseCase,
)
from src.features.reports.data.analytics_repository import SqlAlchemyAnalyticsRepository
from src.features.reports.data.excel_generator import OpenpyxlReportExporter
from src.features.reports.data.ml_predictor import SklearnWaitTimePredictor
from src.features.reports.domain.models import DateBasis, WaitTimeForecast
from src.features.reports.domain.exceptions import (
    InsufficientTrainingHistoryError,
    InvalidDateRangeError,
    UnsupportedExportFormatError,
)
from src.features.reports.domain.ports import (
    IAnalyticsRepository,
    IReportExporter,
    IWaitTimePredictor,
)
from src.features.users.domain.models import User

admin_reports_router = APIRouter()
require_admin_reports = require_roles(
    "admin",
    detail="No tiene privilegios de Administrador para acceder a reportes",
)
_wait_predictor = SklearnWaitTimePredictor()
_excel_exporter = OpenpyxlReportExporter()


class ReportPeriodSchema(BaseModel):
    """Date range included in report response."""

    start_date: date
    end_date: date
    date_basis: DateBasis


class SpecialtyMetricSchema(BaseModel):
    """Per-specialty KPI metrics block."""

    service_id: str
    service_name: str
    total_tokens: int
    attended: int
    absent: int
    cancelled: int
    avg_wait_time_minutes: float


class ManagementReportSummaryResponse(BaseModel):
    """Executive KPI summary + ML wait-time prediction + specialty breakdown."""

    period: ReportPeriodSchema
    total_issued_tokens: int
    total_attended: int
    total_absent: int
    total_cancelled: int
    attendance_rate_percentage: float
    absenteeism_rate_percentage: float
    cancellation_rate_percentage: float
    avg_historical_wait_time_minutes: float
    ai_forecast: WaitTimeForecast
    avg_wait_time_minutes: float
    ml_predicted_wait_time_minutes: float
    metrics_by_specialty: List[SpecialtyMetricSchema]


def get_analytics_repository(
    session: Session = Depends(get_session),
) -> IAnalyticsRepository:
    return SqlAlchemyAnalyticsRepository(session)


def get_wait_time_predictor() -> IWaitTimePredictor:
    return _wait_predictor


def get_report_exporter() -> IReportExporter:
    return _excel_exporter


def get_generate_reports_use_case(
    analytics_repo: IAnalyticsRepository = Depends(get_analytics_repository),
    predictor: IWaitTimePredictor = Depends(get_wait_time_predictor),
    exporter: IReportExporter = Depends(get_report_exporter),
) -> GenerateReportsUseCase:
    return GenerateReportsUseCase(
        analytics_repo=analytics_repo,
        predictor=predictor,
        exporter=exporter,
    )


@admin_reports_router.get(
    "/summary",
    response_model=ManagementReportSummaryResponse,
    status_code=status.HTTP_200_OK,
)
def get_management_report_summary(
    start_date: date = Query(...),
    end_date: date = Query(...),
    service_id: Optional[uuid.UUID] = Query(default=None),
    date_basis: DateBasis = Query(default="created_at"),
    _admin: User = Depends(require_admin_reports),
    use_case: GenerateReportsUseCase = Depends(get_generate_reports_use_case),
) -> ManagementReportSummaryResponse:
    """Return executive KPIs, wait-time ML projections, and specialty breakdown."""
    try:
        stats = use_case.get_summary(
            start_date=start_date,
            end_date=end_date,
            service_id=service_id,
            date_basis=date_basis,
        )
    except InvalidDateRangeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        )

    return ManagementReportSummaryResponse(
        period=ReportPeriodSchema(
            start_date=stats.start_date,
            end_date=stats.end_date,
            date_basis=date_basis,
        ),
        total_issued_tokens=stats.indicators.total_issued_tokens,
        total_attended=stats.indicators.total_attended,
        total_absent=stats.indicators.total_absent,
        total_cancelled=stats.indicators.total_cancelled,
        attendance_rate_percentage=stats.indicators.attendance_rate_percentage,
        absenteeism_rate_percentage=stats.indicators.absenteeism_rate_percentage,
        cancellation_rate_percentage=stats.indicators.cancellation_rate_percentage,
        avg_historical_wait_time_minutes=stats.wait_prediction.avg_wait_time_minutes,
        ai_forecast=stats.wait_prediction.ai_forecast,
        avg_wait_time_minutes=stats.wait_prediction.avg_wait_time_minutes,
        ml_predicted_wait_time_minutes=stats.wait_prediction.ml_predicted_wait_time_minutes,
        metrics_by_specialty=[
            SpecialtyMetricSchema(
                service_id=item.service_id,
                service_name=item.service_name,
                total_tokens=item.total_tokens,
                attended=item.attended,
                absent=item.absent,
                cancelled=item.cancelled,
                avg_wait_time_minutes=item.avg_wait_time_minutes,
            )
            for item in stats.metrics_by_specialty
        ],
    )


class ModelRetrainingResponse(BaseModel):
    message: str
    model_path: str
    training_samples: int
    r2_score: Optional[float]
    retrained_at: datetime


@admin_reports_router.post("/retrain-model", response_model=ModelRetrainingResponse)
def retrain_wait_time_model(
    _admin: User = Depends(require_admin_reports),
    use_case: GenerateReportsUseCase = Depends(get_generate_reports_use_case),
) -> ModelRetrainingResponse:
    try:
        result = use_case.retrain_model()
    except InsufficientTrainingHistoryError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ModelRetrainingResponse(
        message="Modelo predictivo de tiempos de espera reentrenado y guardado exitosamente.",
        model_path=result.model_path,
        training_samples=result.training_samples,
        r2_score=result.r2_score,
        retrained_at=result.retrained_at,
    )


@admin_reports_router.get(
    "/export",
    status_code=status.HTTP_200_OK,
)
def export_management_report(
    start_date: date = Query(...),
    end_date: date = Query(...),
    format: str = Query(default="xlsx"),
    service_id: Optional[uuid.UUID] = Query(default=None),
    date_basis: DateBasis = Query(default="created_at"),
    _admin: User = Depends(require_admin_reports),
    use_case: GenerateReportsUseCase = Depends(get_generate_reports_use_case),
) -> Response:
    """Download executive hospital report as a styled .xlsx workbook."""
    try:
        content = use_case.export_excel(
            start_date=start_date,
            end_date=end_date,
            service_id=service_id,
            date_basis=date_basis,
            fmt=format,
        )
    except InvalidDateRangeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        )
    except UnsupportedExportFormatError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )

    filename = f"report_{start_date.isoformat()}_{end_date.isoformat()}.xlsx"
    return Response(
        content=content,
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )

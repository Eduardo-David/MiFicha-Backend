"""Management Statistics, ML Wait Forecast & Excel Export Use Case (CU-12 / B-011)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timezone
from typing import Optional

from src.features.reports.domain.exceptions import UnsupportedExportFormatError
from src.features.reports.domain.models import (
    DateBasis,
    EstadisticasAtencion,
    EstadisticasEspecialidad,
    IndicadorAusentismo,
    ModelTrainingResult,
    PrediccionTiempoEspera,
)
from src.features.reports.domain.ports import (
    IAnalyticsRepository,
    IReportExporter,
    IWaitTimePredictor,
)


class GenerateReportsUseCase:
    """Aggregate KPIs, local ML wait forecasts, and downloadable Excel reports."""

    def __init__(
        self,
        analytics_repo: IAnalyticsRepository,
        predictor: IWaitTimePredictor,
        exporter: Optional[IReportExporter] = None,
    ) -> None:
        self.analytics_repo = analytics_repo
        self.predictor = predictor
        self.exporter = exporter

    def get_summary(
        self,
        start_date: date,
        end_date: date,
        service_id: Optional[uuid.UUID] = None,
        date_basis: DateBasis = "created_at",
    ) -> EstadisticasAtencion:
        """Compute hospital-wide and per-specialty metrics over [start_date, end_date]."""
        EstadisticasAtencion.validate_date_range(start_date, end_date)
        service_key = str(service_id) if service_id is not None else None
        totals = self.analytics_repo.fetch_specialty_totals(start_date, end_date, service_key, date_basis)
        indicators = IndicadorAusentismo.from_counts(
            total_issued_tokens=sum(item.total_tokens for item in totals),
            total_attended=sum(item.attended for item in totals),
            total_absent=sum(item.absent for item in totals),
            total_cancelled=sum(item.cancelled for item in totals),
        )
        called_count = sum(item.called_count for item in totals)
        avg_wait = sum(item.wait_minutes_sum for item in totals) / called_count if called_count else 0.0
        forecast = self.predictor.forecast(
            self.analytics_repo.fetch_tokens_in_range(start_date, end_date, service_key, date_basis),
            self.analytics_repo.fetch_training_history,
            datetime.combine(end_date, time.min, tzinfo=timezone.utc),
        )
        specialty_metrics = [
            EstadisticasEspecialidad(
                service_id=item.service_id,
                service_name=item.service_name,
                total_tokens=item.total_tokens,
                attended=item.attended,
                absent=item.absent,
                cancelled=item.cancelled,
                avg_wait_time_minutes=item.avg_wait_time_minutes,
            )
            for item in sorted(totals, key=lambda item: item.service_name.casefold())
        ]

        return EstadisticasAtencion(
            start_date=start_date,
            end_date=end_date,
            indicators=indicators,
            wait_prediction=PrediccionTiempoEspera(
                avg_wait_time_minutes=round(avg_wait, 2),
                ml_predicted_wait_time_minutes=forecast.predicted_wait_times_by_position[0].predicted_minutes,
                called_sample_size=called_count,
                ai_forecast=forecast,
            ),
            metrics_by_specialty=specialty_metrics,
        )

    def retrain_model(self) -> ModelTrainingResult:
        return self.predictor.retrain(self.analytics_repo.fetch_training_history())

    def export_excel(
        self,
        start_date: date,
        end_date: date,
        service_id: Optional[uuid.UUID] = None,
        fmt: str = "xlsx",
        date_basis: DateBasis = "created_at",
    ) -> bytes:
        """Generate downloadable Excel (.xlsx) workbook for the selected period."""
        if fmt.strip().lower() != "xlsx":
            raise UnsupportedExportFormatError()
        if self.exporter is None:
            raise UnsupportedExportFormatError(
                "Exportador Excel no configurado en el servidor"
            )
        stats = self.get_summary(
            start_date=start_date,
            end_date=end_date,
            service_id=service_id,
            date_basis=date_basis,
        )
        return self.exporter.export_excel(stats)

"""Management Statistics, ML Wait Forecast & Excel Export Use Case (CU-12 / B-011)."""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date
from typing import Dict, List, Optional

from src.features.reports.domain.exceptions import UnsupportedExportFormatError
from src.features.reports.domain.models import (
    EstadisticasAtencion,
    EstadisticasEspecialidad,
    IndicadorAusentismo,
    PrediccionTiempoEspera,
    TokenAnalyticsRow,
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
    ) -> EstadisticasAtencion:
        """Compute hospital-wide and per-specialty metrics over [start_date, end_date]."""
        EstadisticasAtencion.validate_date_range(start_date, end_date)
        rows = self.analytics_repo.fetch_tokens_in_range(
            start_date=start_date,
            end_date=end_date,
            service_id=str(service_id) if service_id is not None else None,
        )

        total_issued = len(rows)
        total_attended = sum(1 for r in rows if r.estado == "ATENDIDO")
        total_absent = sum(1 for r in rows if r.estado == "NO_ATENDIDO")
        total_cancelled = sum(
            1 for r in rows if r.estado == "CANCELADA_POR_USUARIO"
        )

        indicators = IndicadorAusentismo.from_counts(
            total_issued_tokens=total_issued,
            total_attended=total_attended,
            total_absent=total_absent,
            total_cancelled=total_cancelled,
        )

        called_waits = [
            r.wait_time_minutes for r in rows if r.wait_time_minutes is not None
        ]
        avg_wait = (
            round(sum(called_waits) / len(called_waits), 2) if called_waits else 0.0
        )
        predicted_wait = self.predictor.predict_next_wait_minutes(rows)

        grouped: Dict[tuple[str, str], List[TokenAnalyticsRow]] = defaultdict(list)
        for row in rows:
            grouped[(row.service_id, row.service_name)].append(row)

        specialty_metrics: List[EstadisticasEspecialidad] = []
        for (svc_id, svc_name), svc_rows in sorted(
            grouped.items(),
            key=lambda item: item[0][1].casefold(),
        ):
            svc_waits = [
                r.wait_time_minutes for r in svc_rows if r.wait_time_minutes is not None
            ]
            svc_avg_wait = (
                round(sum(svc_waits) / len(svc_waits), 2) if svc_waits else 0.0
            )
            specialty_metrics.append(
                EstadisticasEspecialidad(
                    service_id=svc_id,
                    service_name=svc_name,
                    total_tokens=len(svc_rows),
                    attended=sum(1 for r in svc_rows if r.estado == "ATENDIDO"),
                    absent=sum(1 for r in svc_rows if r.estado == "NO_ATENDIDO"),
                    cancelled=sum(
                        1 for r in svc_rows if r.estado == "CANCELADA_POR_USUARIO"
                    ),
                    avg_wait_time_minutes=svc_avg_wait,
                )
            )

        return EstadisticasAtencion(
            start_date=start_date,
            end_date=end_date,
            indicators=indicators,
            wait_prediction=PrediccionTiempoEspera(
                avg_wait_time_minutes=avg_wait,
                ml_predicted_wait_time_minutes=predicted_wait,
                called_sample_size=len(called_waits),
            ),
            metrics_by_specialty=specialty_metrics,
        )

    def export_excel(
        self,
        start_date: date,
        end_date: date,
        service_id: Optional[uuid.UUID] = None,
        fmt: str = "xlsx",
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
        )
        return self.exporter.export_excel(stats)

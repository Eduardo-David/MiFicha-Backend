"""Unit tests for Management Reports KPIs, ML Wait Forecast & Excel Export (CU-12 / B-011)."""

from __future__ import annotations

import io
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional

import pytest
from openpyxl import load_workbook

from src.features.reports.application.generate_reports_use_case import (
    GenerateReportsUseCase,
)
from src.features.reports.data.excel_generator import OpenpyxlReportExporter
from src.features.reports.data.ml_predictor import SklearnWaitTimePredictor
from src.features.reports.domain.exceptions import (
    InvalidDateRangeError,
    UnsupportedExportFormatError,
)
from src.features.reports.domain.models import TokenAnalyticsRow
from src.features.reports.domain.ports import IAnalyticsRepository


class _MemAnalyticsRepo(IAnalyticsRepository):
    def __init__(self, rows: List[TokenAnalyticsRow]) -> None:
        self.rows = rows

    def fetch_tokens_in_range(
        self,
        start_date: date,
        end_date: date,
        service_id: Optional[str] = None,
        date_basis: str = "created_at",
    ) -> List[TokenAnalyticsRow]:
        return [
            r
            for r in self.rows
            if start_date <= (r.target_date if date_basis == "target_date" else r.created_at.date()) <= end_date
            and (service_id is None or r.service_id == service_id)
        ]


def _build_sample_rows() -> List[TokenAnalyticsRow]:
    ped_id = str(uuid.uuid4())
    card_id = str(uuid.uuid4())
    t0 = datetime(2026, 11, 10, 8, 0, tzinfo=timezone.utc)
    return [
        # Attended with 10 min wait
        TokenAnalyticsRow(ped_id, "Pediatría", date(2026, 11, 10), "ATENDIDO", t0, t0 + timedelta(minutes=10)),
        # Attended with 20 min wait
        TokenAnalyticsRow(ped_id, "Pediatría", date(2026, 11, 10), "ATENDIDO", t0 + timedelta(hours=1), t0 + timedelta(hours=1, minutes=20)),
        # Absent after 15 min wait (called)
        TokenAnalyticsRow(card_id, "Cardiología", date(2026, 11, 11), "NO_ATENDIDO", t0 + timedelta(days=1), t0 + timedelta(days=1, minutes=15)),
        # Cancelled before call (called_at=None -> excluded from wait avg!)
        TokenAnalyticsRow(card_id, "Cardiología", date(2026, 11, 11), "CANCELADA_POR_USUARIO", t0 + timedelta(days=1), None),
        # Waiting (called_at=None -> excluded from wait avg!)
        TokenAnalyticsRow(ped_id, "Pediatría", date(2026, 11, 12), "EN_ESPERA", t0 + timedelta(days=2), None),
    ]


def test_summary_kpis_null_guard_ml_forecast_and_specialty_breakdown(tmp_path):
    rows = _build_sample_rows()
    uc = GenerateReportsUseCase(
        analytics_repo=_MemAnalyticsRepo(rows),
        predictor=SklearnWaitTimePredictor(tmp_path / "wait_time_model.joblib"),
        exporter=OpenpyxlReportExporter(),
    )

    stats = uc.get_summary(start_date=date(2026, 11, 1), end_date=date(2026, 12, 1))
    assert stats.indicators.total_issued_tokens == 5
    assert stats.indicators.total_attended == 2
    assert stats.indicators.total_absent == 1
    assert stats.indicators.total_cancelled == 1
    assert stats.indicators.attendance_rate_percentage == 40.0
    assert stats.indicators.absenteeism_rate_percentage == 20.0
    assert stats.indicators.cancellation_rate_percentage == 20.0

    # Wait average strictly over the 3 rows where called_at IS NOT NULL: (10 + 20 + 15) / 3 = 15.0
    assert stats.wait_prediction.called_sample_size == 3
    assert stats.wait_prediction.avg_wait_time_minutes == 15.0
    assert stats.wait_prediction.ml_predicted_wait_time_minutes >= 0.0

    # Specialties sorted alphabetically: Cardiología, Pediatría
    assert [s.service_name for s in stats.metrics_by_specialty] == ["Cardiología", "Pediatría"]
    assert stats.metrics_by_specialty[0].avg_wait_time_minutes == 15.0
    assert stats.metrics_by_specialty[1].avg_wait_time_minutes == 15.0


def test_uncalled_only_dataset_avoids_zero_division_and_validates_dates(tmp_path):
    uncalled_only = [
        TokenAnalyticsRow(str(uuid.uuid4()), "Dermatología", date(2026, 11, 5), "EN_ESPERA", datetime(2026, 11, 5, 9, 0, tzinfo=timezone.utc), None)
    ]
    uc = GenerateReportsUseCase(
        analytics_repo=_MemAnalyticsRepo(uncalled_only),
        predictor=SklearnWaitTimePredictor(tmp_path / "wait_time_model.joblib"),
        exporter=OpenpyxlReportExporter(),
    )

    stats = uc.get_summary(date(2026, 11, 1), date(2026, 11, 30))
    assert stats.indicators.total_issued_tokens == 1
    assert stats.wait_prediction.avg_wait_time_minutes == 0.0
    assert stats.wait_prediction.ml_predicted_wait_time_minutes == 0.0

    with pytest.raises(InvalidDateRangeError):
        uc.get_summary(date(2026, 12, 5), date(2026, 11, 1))

    with pytest.raises(UnsupportedExportFormatError):
        uc.export_excel(date(2026, 11, 1), date(2026, 11, 30), fmt="csv")


def test_openpyxl_exporter_generates_valid_styled_workbook(tmp_path):
    uc = GenerateReportsUseCase(
        analytics_repo=_MemAnalyticsRepo(_build_sample_rows()),
        predictor=SklearnWaitTimePredictor(tmp_path / "wait_time_model.joblib"),
        exporter=OpenpyxlReportExporter(),
    )
    xlsx_bytes = uc.export_excel(date(2026, 11, 1), date(2026, 12, 1))
    wb = load_workbook(io.BytesIO(xlsx_bytes))
    ws = wb["Reporte Gerencial"]
    assert ws["A1"].value == "MiFicha Hospital - Reporte Estadístico de Gestión"
    values = [ws.cell(row=r, column=1).value for r in range(1, ws.max_row + 1)]
    assert "Total Fichas Emitidas" in values
    assert "Cardiología" in values
    assert "Pediatría" in values


def test_forecast_loads_existing_artifact_without_reading_history(tmp_path):
    rows = _build_sample_rows()
    model_path = tmp_path / "models" / "wait_time_model.joblib"
    reference = rows[-1].created_at

    trained = SklearnWaitTimePredictor(model_path).forecast(rows, lambda: rows, reference)
    assert model_path.is_file()
    assert trained.model_metrics.mae_minutes is not None

    def unexpected_history_read():
        pytest.fail("A persisted model must not trigger cold-start training")

    loaded = SklearnWaitTimePredictor(model_path).forecast(rows, unexpected_history_read, reference)
    assert loaded == trained
    assert [item.queue_position for item in loaded.predicted_wait_times_by_position] == list(range(1, 6))
    assert all(item.predicted_minutes >= 0 for item in loaded.predicted_wait_times_by_position)


def test_forecast_ignores_booking_lead_time_and_labels_queue_baseline(tmp_path):
    service_id = str(uuid.uuid4())
    day = date(2026, 11, 12)
    call = datetime(2026, 11, 12, 14, tzinfo=timezone.utc)
    rows = [
        TokenAnalyticsRow(
            service_id, "Pediatria", day, "ATENDIDO", call - timedelta(hours=18),
            call, doctor_id="doctor", completed_at=call + timedelta(minutes=12),
        ),
        TokenAnalyticsRow(
            service_id, "Pediatria", day, "ATENDIDO", call - timedelta(minutes=10),
            call, doctor_id="doctor", completed_at=call + timedelta(minutes=12),
        ),
    ]

    predictor = SklearnWaitTimePredictor(tmp_path / "wait_time_model.joblib")
    result = predictor.forecast(rows, lambda: rows, call)
    assert result.training_samples == 1
    assert result.prediction_source == "queue_baseline"
    assert result.model_metrics.mae_minutes is None
    assert [p.predicted_minutes for p in result.predicted_wait_times_by_position] == [0, 12, 24, 36, 48]

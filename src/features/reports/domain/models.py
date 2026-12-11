"""Pure domain entities and KPI formulas for Management Reports (CU-12 / B-011).

Zero external dependencies: only Python standard library.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import List, Literal, Optional

from .exceptions import InvalidDateRangeError

DateBasis = Literal["created_at", "target_date"]


@dataclass(frozen=True, slots=True)
class TokenAnalyticsRow:
    """Immutable projection of one appointment token for statistical calculation."""

    service_id: str
    service_name: str
    target_date: date
    estado: str
    created_at: datetime
    called_at: Optional[datetime]

    queue_position: int = 1
    doctor_id: Optional[str] = None
    completed_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @property
    def wait_time_minutes(self) -> Optional[float]:
        """Compute wait time strictly from created_at to called_at (null guard)."""
        if self.called_at is None:
            return None
        delta_seconds = (self.called_at - self.created_at).total_seconds()
        return delta_seconds / 60.0


@dataclass(frozen=True, slots=True)
class IndicadorAusentismo:
    """Aggregate token volume and percentage KPI indicators."""

    total_issued_tokens: int
    total_attended: int
    total_absent: int
    total_cancelled: int
    attendance_rate_percentage: float
    absenteeism_rate_percentage: float
    cancellation_rate_percentage: float

    @classmethod
    def from_counts(
        cls,
        total_issued_tokens: int,
        total_attended: int,
        total_absent: int,
        total_cancelled: int,
    ) -> IndicadorAusentismo:
        """Compute percentage KPIs safely avoiding division by zero."""
        if total_issued_tokens <= 0:
            return cls(
                total_issued_tokens=0,
                total_attended=0,
                total_absent=0,
                total_cancelled=0,
                attendance_rate_percentage=0.0,
                absenteeism_rate_percentage=0.0,
                cancellation_rate_percentage=0.0,
            )
        return cls(
            total_issued_tokens=total_issued_tokens,
            total_attended=total_attended,
            total_absent=total_absent,
            total_cancelled=total_cancelled,
            attendance_rate_percentage=round(
                (total_attended / total_issued_tokens) * 100.0, 2
            ),
            absenteeism_rate_percentage=round(
                (total_absent / total_issued_tokens) * 100.0, 2
            ),
            cancellation_rate_percentage=round(
                (total_cancelled / total_issued_tokens) * 100.0, 2
            ),
        )


@dataclass(frozen=True, slots=True)
class ModelMetrics:
    r2_score: Optional[float]
    mae_minutes: Optional[float]


@dataclass(frozen=True, slots=True)
class PronosticoTiempoEspera:
    queue_position: int
    predicted_minutes: float


@dataclass(frozen=True, slots=True)
class WaitTimeForecast:
    model_loaded_from: Optional[str]
    model_metrics: ModelMetrics
    predicted_wait_times_by_position: List[PronosticoTiempoEspera]
    predicted_bottleneck_hours: List[str]
    prediction_source: Literal["model", "queue_baseline", "unavailable"] = "model"
    training_samples: int = 0


@dataclass(frozen=True, slots=True)
class ModelTrainingResult:
    model_path: str
    training_samples: int
    r2_score: Optional[float]
    retrained_at: datetime


@dataclass(frozen=True, slots=True)
class PrediccionTiempoEspera:
    """Historical wait average paired with local ML regression forecast."""

    avg_wait_time_minutes: float
    ml_predicted_wait_time_minutes: float
    called_sample_size: int
    ai_forecast: WaitTimeForecast


@dataclass(frozen=True, slots=True)
class EstadisticasEspecialidad:
    """Per-specialty token breakdown and average wait time."""

    service_id: str
    service_name: str
    total_tokens: int
    attended: int
    absent: int
    cancelled: int
    avg_wait_time_minutes: float


@dataclass(frozen=True, slots=True)
class SpecialtyTotals:
    service_id: str
    service_name: str
    total_tokens: int
    attended: int
    absent: int
    cancelled: int
    called_count: int
    wait_minutes_sum: float

    @property
    def avg_wait_time_minutes(self) -> float:
        return round(self.wait_minutes_sum / self.called_count, 2) if self.called_count else 0.0


@dataclass(frozen=True, slots=True)
class EstadisticasAtencion:
    """Complete hospital management report aggregate for a date interval."""

    start_date: date
    end_date: date
    indicators: IndicadorAusentismo
    wait_prediction: PrediccionTiempoEspera
    metrics_by_specialty: List[EstadisticasEspecialidad]

    @staticmethod
    def validate_date_range(start_date: date, end_date: date) -> None:
        """Ensure chronological date interval (start_date <= end_date)."""
        if start_date > end_date:
            raise InvalidDateRangeError()

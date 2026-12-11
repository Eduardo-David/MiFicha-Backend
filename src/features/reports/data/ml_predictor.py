"""Local wait-time forecasting, with an atomically replaced joblib artifact."""

from __future__ import annotations

import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean, median
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Callable

from src.features.appointments.domain.models import DEFAULT_CONSULTATION_MINUTES
from src.features.reports.domain.exceptions import InsufficientTrainingHistoryError
from src.features.reports.domain.models import (
    ModelMetrics,
    ModelTrainingResult,
    PronosticoTiempoEspera,
    TokenAnalyticsRow,
    WaitTimeForecast,
)
from src.features.reports.domain.ports import IWaitTimePredictor

MODEL_VERSION = 2
MODEL_PATH = "/media/models/wait_time_model.joblib"
HOSPITAL_TIMEZONE = timezone(timedelta(hours=-4))
BUSINESS_HOURS = range(8, 19)
CANCELLED = "CANCELADA_POR_USUARIO"


def _consultation_minutes(row: TokenAnalyticsRow) -> float | None:
    if row.estado == "ATENDIDO" and row.called_at and row.completed_at:
        minutes = (row.completed_at - row.called_at).total_seconds() / 60
        return minutes if minutes >= 0 else None
    return None


def _training_data(
    rows: list[TokenAnalyticsRow],
) -> tuple[list[list[float]], list[float], dict[str | None, float]]:
    ordered = sorted(rows, key=lambda row: row.created_at)
    events = []
    consultation_minutes: dict[str | None, list[float]] = defaultdict(list)
    for row in ordered:
        duration = _consultation_minutes(row)
        if duration is not None:
            events.append((row.completed_at, row.doctor_id, duration))
            consultation_minutes[row.doctor_id].append(duration)
        if row.estado == CANCELLED and row.updated_at is not None:
            events.append((row.updated_at, None, None))
    events.sort(key=lambda event: event[0])

    totals: dict[str | None, float] = defaultdict(float)
    counts: dict[str | None, int] = defaultdict(int)
    event_index = cancelled = 0
    features, targets = [], []
    for issued, row in enumerate(ordered):
        while event_index < len(events) and events[event_index][0] < row.created_at:
            _, doctor_id, duration = events[event_index]
            event_index += 1
            if duration is None:
                cancelled += 1
            else:
                totals[doctor_id] += duration
                counts[doctor_id] += 1

        wait = row.wait_time_minutes
        local_time = row.created_at.astimezone(HOSPITAL_TIMEZONE)
        # Advance bookings measure reservation lead time, not same-day queue waits.
        if (
            wait is None or wait < 0 or local_time.date() != row.target_date
            or row.called_at.astimezone(HOSPITAL_TIMEZONE).date() != row.target_date
        ):
            continue
        features.append([
            row.queue_position,
            totals[row.doctor_id] / counts[row.doctor_id] if counts[row.doctor_id] else 0.0,
            local_time.weekday(),
            min(max(local_time.hour, BUSINESS_HOURS.start), BUSINESS_HOURS.stop - 1),
            min(cancelled / issued, 1.0) if issued else 0.0,
        ])
        targets.append(wait)
    return features, targets, {doctor: mean(durations) for doctor, durations in consultation_minutes.items()}


class SklearnWaitTimePredictor(IWaitTimePredictor):
    """Train on called tokens and reuse the persisted model across requests."""

    def __init__(self, model_path: str | Path = MODEL_PATH) -> None:
        self.model_path = Path(model_path)
        self._lock = Lock()

    def _fit_and_save(self, rows: list[TokenAnalyticsRow]):
        import joblib
        from sklearn.ensemble import RandomForestRegressor
        from sklearn.metrics import mean_absolute_error, r2_score

        features, targets, doctor_averages = _training_data(rows)
        if not targets:
            raise InsufficientTrainingHistoryError("No hay fichas emitidas y llamadas el dia de la cita para entrenar el modelo")

        model = RandomForestRegressor(n_estimators=50, random_state=42)
        metrics = ModelMetrics(None, None)
        if len(targets) >= 3:
            validation_size = max(2, len(targets) // 5)
            split = len(targets) - validation_size
            model.fit(features[:split], targets[:split])
            predicted = model.predict(features[split:]).clip(min=0.0)
            metrics = ModelMetrics(
                r2_score=(
                    round(float(r2_score(targets[split:], predicted)), 4)
                    if len(set(targets[split:])) > 1 else None
                ),
                mae_minutes=round(float(mean_absolute_error(targets[split:], predicted)), 4),
            )
        model.fit(features, targets)
        artifact = {
            "version": MODEL_VERSION,
            "model": model,
            "metrics": metrics,
            "doctor_averages": doctor_averages,
            "training_samples": len(targets),
        }
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.model_path.parent, delete=False) as handle:
            staged = Path(handle.name)
        try:
            joblib.dump(artifact, staged)
            os.replace(staged, self.model_path)
        finally:
            staged.unlink(missing_ok=True)
        return artifact, len(targets)

    def retrain(self, rows: list[TokenAnalyticsRow]) -> ModelTrainingResult:
        with self._lock:
            artifact, sample_count = self._fit_and_save(rows)
            return ModelTrainingResult(
                self.model_path.as_posix(), sample_count, artifact["metrics"].r2_score,
                datetime.now(timezone.utc),
            )

    def forecast(
        self,
        rows: list[TokenAnalyticsRow],
        load_history: Callable[[], list[TokenAnalyticsRow]],
        reference: datetime,
    ) -> WaitTimeForecast:
        import joblib

        with self._lock:
            artifact = joblib.load(self.model_path) if self.model_path.is_file() else None
            if not isinstance(artifact, dict) or artifact.get("version") != MODEL_VERSION:
                try:
                    artifact, _ = self._fit_and_save(load_history())
                except InsufficientTrainingHistoryError:
                    return WaitTimeForecast(None, ModelMetrics(None, None), [
                        PronosticoTiempoEspera(position, 0.0) for position in range(1, 6)
                    ], [], prediction_source="unavailable")

        doctor_averages = artifact["doctor_averages"]
        report_doctors = {row.doctor_id for row in rows}
        durations = [doctor_averages[doctor] for doctor in report_doctors if doctor in doctor_averages]
        doctor_avg = mean(durations or doctor_averages.values()) if doctor_averages else 0.0
        cancellation_rate = sum(row.estado == CANCELLED for row in rows) / len(rows) if rows else 0.0

        positions = range(1, 6)
        contexts = [
            [position, doctor_avg, reference.weekday(), hour, cancellation_rate]
            for hour in BUSINESS_HOURS for position in positions
        ]
        predictions = artifact["model"].predict(contexts).clip(min=0.0)
        hourly = predictions.reshape(len(BUSINESS_HOURS), len(positions))
        hourly_means = hourly.mean(axis=1)
        overall_mean = hourly_means.mean()
        position_means = hourly.mean(axis=0)
        sample_count = artifact["training_samples"]
        if sample_count < 3 or float(position_means.max() - position_means.min()) < 0.01:
            positive_durations = [duration for duration in (durations or doctor_averages.values()) if duration > 0]
            pace = median(positive_durations) if positive_durations else DEFAULT_CONSULTATION_MINUTES
            return WaitTimeForecast(
                self.model_path.as_posix(),
                artifact["metrics"],
                [
                    PronosticoTiempoEspera(position, round((position - 1) * pace, 2))
                    for position in positions
                ],
                [],
                prediction_source="queue_baseline",
                training_samples=sample_count,
            )
        return WaitTimeForecast(
            self.model_path.as_posix(),
            artifact["metrics"],
            [
                PronosticoTiempoEspera(position, round(float(prediction), 2))
                for position, prediction in zip(positions, position_means)
            ],
            [
                f"{hour:02d}:00-{hour + 1:02d}:00"
                for hour, predicted in zip(BUSINESS_HOURS, hourly_means)
                if predicted > overall_mean + 0.01
            ],
            training_samples=sample_count,
        )

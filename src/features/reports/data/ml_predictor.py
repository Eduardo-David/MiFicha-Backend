"""Local offline scikit-learn/numpy wait-time prediction adapter (CU-12 / B-011)."""

from __future__ import annotations

import zlib
from typing import List, Optional

from src.features.reports.domain.models import TokenAnalyticsRow
from src.features.reports.domain.ports import IWaitTimePredictor


def _encode_service(service_id: str) -> float:
    return float(zlib.crc32(service_id.encode("utf-8")) % 100)


class SklearnWaitTimePredictor(IWaitTimePredictor):
    """Fit a local Ridge regression over historical wait times (hour, specialty, day)."""

    def predict_next_wait_minutes(
        self,
        rows: List[TokenAnalyticsRow],
        target_hour: Optional[int] = None,
    ) -> float:
        called = [row for row in rows if row.wait_time_minutes is not None]
        if not called:
            return 0.0

        if len(called) < 2:
            return round(float(called[0].wait_time_minutes or 0.0), 2)

        # Lazy import keeps FastAPI startup lightweight and reduces idle RAM on 512MB tiers
        import numpy as np
        from sklearn.linear_model import Ridge

        waits = np.array([row.wait_time_minutes for row in called], dtype=float)
        features = np.array(
            [
                [
                    float(row.created_at.hour),
                    _encode_service(row.service_id),
                    float(row.target_date.weekday()),
                ]
                for row in called
            ],
            dtype=float,
        )
        model = Ridge(alpha=1.0)
        model.fit(features, waits)

        last_row = called[-1]
        query_hour = float(
            target_hour if target_hour is not None else last_row.created_at.hour
        )
        query_vector = np.array(
            [
                [
                    query_hour,
                    _encode_service(last_row.service_id),
                    float(last_row.target_date.weekday()),
                ]
            ],
            dtype=float,
        )
        predicted = float(model.predict(query_vector)[0])
        return round(max(0.0, predicted), 2)

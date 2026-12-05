"""Ports (abstract interfaces) for Management Reports bounded context."""

from __future__ import annotations

import abc
from datetime import date
from typing import List, Optional

from .models import EstadisticasAtencion, TokenAnalyticsRow


class IAnalyticsRepository(abc.ABC):
    """Port for querying aggregated appointment metrics over a date window."""

    @abc.abstractmethod
    def fetch_tokens_in_range(
        self,
        start_date: date,
        end_date: date,
        service_id: Optional[str] = None,
    ) -> List[TokenAnalyticsRow]:
        """Return token projection rows within [start_date, end_date]."""
        raise NotImplementedError


class IWaitTimePredictor(abc.ABC):
    """Port for local ML wait-time prediction."""

    @abc.abstractmethod
    def predict_next_wait_minutes(
        self,
        rows: List[TokenAnalyticsRow],
        target_hour: Optional[int] = None,
    ) -> float:
        """Fit local regression on called tokens and forecast next wait duration."""
        raise NotImplementedError


class IReportExporter(abc.ABC):
    """Port for generating downloadable binary management report workbooks."""

    @abc.abstractmethod
    def export_excel(self, stats: EstadisticasAtencion) -> bytes:
        """Render management statistics into an .xlsx byte stream."""
        raise NotImplementedError

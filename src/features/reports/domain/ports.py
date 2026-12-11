"""Ports (abstract interfaces) for Management Reports bounded context."""

from __future__ import annotations

import abc
from collections import defaultdict
from datetime import date, datetime
from typing import Callable, List, Optional

from .models import (
    DateBasis, EstadisticasAtencion, ModelTrainingResult, SpecialtyTotals, TokenAnalyticsRow, WaitTimeForecast,
)


class IAnalyticsRepository(abc.ABC):
    """Port for querying aggregated appointment metrics over a date window."""

    @abc.abstractmethod
    def fetch_tokens_in_range(
        self,
        start_date: date,
        end_date: date,
        service_id: Optional[str] = None,
        date_basis: DateBasis = "created_at",
    ) -> List[TokenAnalyticsRow]:
        """Return token projection rows within [start_date, end_date]."""
        raise NotImplementedError


    def fetch_specialty_totals(
        self, start_date: date, end_date: date, service_id: Optional[str] = None,
        date_basis: DateBasis = "created_at",
    ) -> List[SpecialtyTotals]:
        """Aggregate the token projection for repositories without SQL."""
        groups = defaultdict(list)
        for row in self.fetch_tokens_in_range(start_date, end_date, service_id, date_basis):
            groups[row.service_id, row.service_name].append(row)

        totals = []
        for (key, name), rows in groups.items():
            waits = [wait for row in rows if (wait := row.wait_time_minutes) is not None]
            totals.append(SpecialtyTotals(
                key, name, len(rows),
                sum(row.estado == "ATENDIDO" for row in rows),
                sum(row.estado == "NO_ATENDIDO" for row in rows),
                sum(row.estado == "CANCELADA_POR_USUARIO" for row in rows),
                len(waits), sum(waits),
            ))
        return totals

    def fetch_training_history(self) -> List[TokenAnalyticsRow]:
        """Return all available history independently of the report filters."""
        return self.fetch_tokens_in_range(date.min, date.max)


class IWaitTimePredictor(abc.ABC):
    """Port for local ML wait-time prediction."""

    @abc.abstractmethod
    def forecast(
        self,
        rows: List[TokenAnalyticsRow],
        load_history: Callable[[], List[TokenAnalyticsRow]],
        reference: datetime,
    ) -> WaitTimeForecast:
        raise NotImplementedError

    @abc.abstractmethod
    def retrain(self, rows: List[TokenAnalyticsRow]) -> ModelTrainingResult:
        raise NotImplementedError


class IReportExporter(abc.ABC):
    """Port for generating downloadable binary management report workbooks."""

    @abc.abstractmethod
    def export_excel(self, stats: EstadisticasAtencion) -> bytes:
        """Render management statistics into an .xlsx byte stream."""
        raise NotImplementedError

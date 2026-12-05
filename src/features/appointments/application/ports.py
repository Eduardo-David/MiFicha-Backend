"""Application layer ports for Medical Appointments."""

from __future__ import annotations

import abc
import uuid
from dataclasses import dataclass
from datetime import date, time


@dataclass(frozen=True, slots=True)
class DailyScheduleConfig:
    """Schedule configuration resolved for a doctor/service on a target date."""

    start_time: time
    max_tokens: int


class IAppointmentUnitOfWork(abc.ABC):
    """Abstract Unit of Work for atomic appointment transactions."""

    @abc.abstractmethod
    def __enter__(self) -> IAppointmentUnitOfWork:
        raise NotImplementedError

    @abc.abstractmethod
    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def commit(self) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def rollback(self) -> None:
        raise NotImplementedError


class IScheduleQuotaProvider(abc.ABC):
    """Port providing daily start time and max quota before B-005 integration."""

    @abc.abstractmethod
    def get_daily_config(
        self,
        service_id: str,
        doctor_id: uuid.UUID,
        target_date: date,
    ) -> DailyScheduleConfig:
        """Return start_time and max_tokens for the requested service/doctor/date."""
        raise NotImplementedError

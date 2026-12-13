"""Schedule quota provider adapter connecting B-002 to B-005 schedules."""

from __future__ import annotations

import uuid
from datetime import date, time

from src.features.appointments.application.ports import (
    DailyScheduleConfig,
    IScheduleQuotaProvider,
    SlotAllocation,
)
from src.features.appointments.domain.models import DEFAULT_DAILY_QUOTA
from src.features.services.domain.models import DayOfWeekEnum, Shift
from src.features.services.data.dated_schedules import DatedSchedules
from src.features.services.domain.ports import IScheduleRepository


class ScheduleRepositoryQuotaProvider(IScheduleQuotaProvider):
    """Resolve doctor start time and daily token quota from configured schedules."""

    def __init__(
        self,
        schedule_repo: IScheduleRepository,
        fallback_start_time: time = time(8, 0),
        fallback_max_tokens: int = DEFAULT_DAILY_QUOTA,
    ) -> None:
        self.schedule_repo = schedule_repo
        self.fallback_start_time = fallback_start_time
        self.fallback_max_tokens = fallback_max_tokens

    def get_daily_config(
        self,
        service_id: str,
        doctor_id: uuid.UUID,
        target_date: date,
    ) -> DailyScheduleConfig:
        weekday = list(DayOfWeekEnum)[target_date.weekday()]
        blocks = [
            b
            for b in self.schedule_repo.get_for_doctor_and_day(doctor_id, weekday)
            if b.service_id == service_id and b.is_active
        ]
        if not blocks:
            return DailyScheduleConfig(
                start_time=self.fallback_start_time,
                max_tokens=self.fallback_max_tokens,
            )

        earliest_start = min(block.start_time for block in blocks)
        total_quota = sum(block.max_tokens for block in blocks)
        return DailyScheduleConfig(start_time=earliest_start, max_tokens=total_quota)


class DatedScheduleQuotaProvider(ScheduleRepositoryQuotaProvider):
    def __init__(self, schedule_repo: IScheduleRepository, dated: DatedSchedules) -> None:
        super().__init__(schedule_repo)
        self.dated = dated

    def reserve_slot(
        self, service_id: str, doctor_id: uuid.UUID, target_date: date,
        turno: Shift | None, schedule_id: str | None,
    ) -> SlotAllocation:
        return self.dated.reserve_slot(service_id, doctor_id, target_date, turno, schedule_id)

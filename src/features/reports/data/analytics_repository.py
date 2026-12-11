"""SQLModel/PostgreSQL read-only analytics repository for Management Reports (B-011)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import List, Optional

from sqlalchemy import extract, func
from sqlmodel import Session, select

from src.features.appointments.data.models import FichaMedicaDB
from src.features.reports.domain.models import DateBasis, SpecialtyTotals, TokenAnalyticsRow
from src.features.reports.domain.ports import IAnalyticsRepository
from src.features.services.data.models import ServicioMedicoDB


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class SqlAlchemyAnalyticsRepository(IAnalyticsRepository):
    """Read-only SQL aggregation adapter querying tokens and specialty names."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def fetch_training_history(self) -> List[TokenAnalyticsRow]:
        return self._fetch_tokens()

    def fetch_tokens_in_range(
        self,
        start_date: date,
        end_date: date,
        service_id: Optional[str] = None,
        date_basis: DateBasis = "created_at",
    ) -> List[TokenAnalyticsRow]:
        return self._fetch_tokens(*self._period_filters(start_date, end_date, service_id, date_basis))

    def fetch_specialty_totals(
        self, start_date: date, end_date: date, service_id: Optional[str] = None,
        date_basis: DateBasis = "created_at",
    ) -> List[SpecialtyTotals]:
        token = FichaMedicaDB
        service = ServicioMedicoDB
        waits = extract("epoch", token.called_at - token.created_at) / 60.0
        stmt = (
            select(
                token.service_id,
                service.nombre,
                func.count(),
                func.count().filter(token.estado == "ATENDIDO"),
                func.count().filter(token.estado == "NO_ATENDIDO"),
                func.count().filter(token.estado == "CANCELADA_POR_USUARIO"),
                func.count(token.called_at),
                func.coalesce(func.sum(waits), 0),
            )
            .join(service, token.service_id == service.id)
            .where(*self._period_filters(start_date, end_date, service_id, date_basis))
            .group_by(token.service_id, service.nombre)
        )
        return [
            SpecialtyTotals(*row[:-1], float(row[-1]))
            for row in self.session.exec(stmt)
        ]

    @staticmethod
    def _period_filters(
        start_date: date, end_date: date, service_id: Optional[str], date_basis: DateBasis,
    ):
        token = FichaMedicaDB
        if date_basis == "target_date":
            filters = [token.target_date.between(start_date, end_date)]
        else:
            filters = [token.created_at >= datetime.combine(start_date, time.min, tzinfo=timezone.utc)]
            if end_date < date.max:
                cutoff = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=timezone.utc)
                filters.append(token.created_at < cutoff)
        if service_id is not None:
            filters.append(FichaMedicaDB.service_id == service_id)
        return filters

    def _fetch_tokens(
        self,
        *filters,
    ) -> List[TokenAnalyticsRow]:
        stmt = (
            select(
                FichaMedicaDB.service_id,
                ServicioMedicoDB.nombre,
                FichaMedicaDB.target_date,
                FichaMedicaDB.estado,
                FichaMedicaDB.created_at,
                FichaMedicaDB.called_at,
                FichaMedicaDB.token_number,
                FichaMedicaDB.doctor_id,
                FichaMedicaDB.completed_at,
                FichaMedicaDB.updated_at,
            )
            .join(ServicioMedicoDB, FichaMedicaDB.service_id == ServicioMedicoDB.id)
            .where(*filters)
            .order_by(FichaMedicaDB.created_at, FichaMedicaDB.id)
        )

        rows = self.session.exec(stmt).all()
        return [
            TokenAnalyticsRow(
                service_id=row[0],
                service_name=row[1],
                target_date=row[2],
                estado=row[3],
                created_at=_as_utc(row[4]),
                called_at=_as_utc(row[5]) if row[5] is not None else None,
                queue_position=row[6],
                doctor_id=str(row[7]),
                completed_at=_as_utc(row[8]) if row[8] is not None else None,
                updated_at=_as_utc(row[9]),
            )
            for row in rows
        ]

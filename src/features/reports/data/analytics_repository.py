"""SQLModel/PostgreSQL read-only analytics repository for Management Reports (B-011)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import List, Optional

from sqlmodel import Session, select

from src.features.appointments.data.models import FichaMedicaDB
from src.features.reports.domain.models import TokenAnalyticsRow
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

    def fetch_tokens_in_range(
        self,
        start_date: date,
        end_date: date,
        service_id: Optional[str] = None,
    ) -> List[TokenAnalyticsRow]:
        stmt = (
            select(
                FichaMedicaDB.service_id,
                ServicioMedicoDB.nombre,
                FichaMedicaDB.target_date,
                FichaMedicaDB.estado,
                FichaMedicaDB.created_at,
                FichaMedicaDB.called_at,
            )
            .join(ServicioMedicoDB, FichaMedicaDB.service_id == ServicioMedicoDB.id)
            .where(
                FichaMedicaDB.target_date >= start_date,
                FichaMedicaDB.target_date <= end_date,
            )
            .order_by(FichaMedicaDB.target_date.asc(), FichaMedicaDB.created_at.asc())
        )
        if service_id is not None:
            stmt = stmt.where(FichaMedicaDB.service_id == service_id)

        rows = self.session.exec(stmt).all()
        return [
            TokenAnalyticsRow(
                service_id=row[0],
                service_name=row[1],
                target_date=row[2],
                estado=row[3],
                created_at=_as_utc(row[4]),
                called_at=_as_utc(row[5]) if row[5] is not None else None,
            )
            for row in rows
        ]

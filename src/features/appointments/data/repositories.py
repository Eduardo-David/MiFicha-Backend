"""SQLModel/PostgreSQL adapters for Appointments, Locks, and Sanctions."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import List, Optional

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.data.models import (
    ColaDiariaDB,
    FichaMedicaDB,
    ImpugnacionSancionDB,
    SancionPacienteDB,
)
from src.features.appointments.domain.exceptions import (
    AppointmentDomainException,
    CuposAgotadosError,
    DuplicateSanctionEventError,
    ImpugnacionDuplicadaError,
)
from src.features.appointments.domain.models import (
    EstadoFicha,
    EstadoImpugnacion,
    FichaMedica,
    ImpugnacionSancion,
    SancionPaciente,
)
from src.features.users.data.models import Persona as DbPersona, User as DbUser
from src.features.appointments.domain.ports import (
    IAppealRepository,
    ISanctionRepository,
    ITokenRepository,
    QueueSnapshot,
)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _opt_utc(dt: Optional[datetime]) -> Optional[datetime]:
    return _as_utc(dt) if dt is not None else None


class SqlAlchemyAppointmentUnitOfWork(IAppointmentUnitOfWork):
    """Manages atomic PostgreSQL transactions for appointments."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def __enter__(self) -> IAppointmentUnitOfWork:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is not None:
            self.rollback()

    def commit(self) -> None:
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise AppointmentDomainException(
                "No se pudo completar la operación por conflicto de concurrencia"
            ) from exc

    def rollback(self) -> None:
        self.session.rollback()


class SqlAlchemyTokenRepository(ITokenRepository):
    """PostgreSQL implementation of ITokenRepository with SELECT FOR UPDATE locking."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _to_domain(row: FichaMedicaDB) -> FichaMedica:
        return FichaMedica(
            id=row.id,
            paciente_id=row.paciente_id,
            service_id=row.service_id,
            doctor_id=row.doctor_id,
            target_date=row.target_date,
            token_number=row.token_number,
            estimated_time=_as_utc(row.estimated_time),
            estado=EstadoFicha(row.estado),
            schedule_id=row.schedule_id,
            turno=row.turno,
            reagendado=row.reagendado,
            rescheduled_at=_opt_utc(row.rescheduled_at),
            umbral_alerta=row.umbral_alerta,
            alerta_enviada=row.alerta_enviada,
            called_at=_opt_utc(row.called_at),
            tolerance_expires_at=_opt_utc(row.tolerance_expires_at),
            completed_at=_opt_utc(row.completed_at),
            created_at=_as_utc(row.created_at),
            updated_at=_as_utc(row.updated_at),
        )

    def save(self, token: FichaMedica) -> None:
        db_token = self.session.exec(
            select(FichaMedicaDB).where(FichaMedicaDB.id == token.id)
        ).first()
        if db_token is None:
            db_token = FichaMedicaDB(
                id=token.id,
                paciente_id=token.paciente_id,
                service_id=token.service_id,
                doctor_id=token.doctor_id,
                target_date=token.target_date,
                token_number=token.token_number,
                estimated_time=_as_utc(token.estimated_time),
                estado=token.estado.value,
                schedule_id=token.schedule_id,
                turno=token.turno,
                reagendado=token.reagendado,
                rescheduled_at=_opt_utc(token.rescheduled_at),
                umbral_alerta=token.umbral_alerta,
                alerta_enviada=token.alerta_enviada,
                called_at=_opt_utc(token.called_at),
                tolerance_expires_at=_opt_utc(token.tolerance_expires_at),
                completed_at=_opt_utc(token.completed_at),
                created_at=_as_utc(token.created_at),
                updated_at=_as_utc(token.updated_at),
            )
            self.session.add(db_token)
        else:
            db_token.estado = token.estado.value
            db_token.umbral_alerta = token.umbral_alerta
            db_token.alerta_enviada = token.alerta_enviada
            db_token.called_at = _opt_utc(token.called_at)
            db_token.tolerance_expires_at = _opt_utc(token.tolerance_expires_at)
            db_token.completed_at = _opt_utc(token.completed_at)
            db_token.updated_at = _as_utc(token.updated_at)
        self.session.flush()

    def find_by_id(self, token_id: uuid.UUID) -> Optional[FichaMedica]:
        row = self.session.exec(
            select(FichaMedicaDB).where(FichaMedicaDB.id == token_id).with_for_update().execution_options(populate_existing=True)
        ).first()
        return self._to_domain(row) if row is not None else None

    def list_for_doctor(
        self,
        doctor_id: uuid.UUID,
        service_id: str,
        target_date: date,
        estado: Optional[EstadoFicha] = None,
    ) -> list[tuple[FichaMedica, Optional[str], Optional[str], Optional[str]]]:
        """Return the doctor's tokens with available patient contact details."""
        token = FichaMedicaDB
        statement = (
            select(
                token, DbUser.full_name, DbPersona.first_name, DbPersona.last_name,
                DbPersona.identity_card, DbPersona.phone,
            )
            .outerjoin(DbUser, token.paciente_id == DbUser.id)
            .outerjoin(DbPersona, DbUser.persona_id == DbPersona.id)
            .where(
                token.doctor_id == doctor_id,
                token.service_id == service_id,
                token.target_date == target_date,
            )
            .order_by(token.token_number, token.id)
        )
        if estado is not None:
            statement = statement.where(token.estado == estado.value)

        results = []
        for row, full_name, first_name, last_name, identity_card, phone in self.session.exec(statement):
            persona_name = " ".join(filter(None, (first_name, last_name))).strip()
            patient_name = (full_name or "").strip() or persona_name or None
            results.append((self._to_domain(row), patient_name, identity_card, phone))
        return results

    def find_active_by_patient_and_service(
        self,
        paciente_id: uuid.UUID,
        service_id: str,
    ) -> Optional[FichaMedica]:
        row = self.session.exec(
            select(FichaMedicaDB).where(
                FichaMedicaDB.paciente_id == paciente_id,
                FichaMedicaDB.service_id == service_id,
                FichaMedicaDB.estado == EstadoFicha.EN_ESPERA.value,
            )
        ).first()
        return self._to_domain(row) if row is not None else None

    def validate_call_window(self, token: FichaMedica, current_time: Optional[datetime]) -> None:
        from src.features.services.data.dated_schedules import DatedSchedules

        DatedSchedules(self.session).validate_call_window(token, current_time)

    def lock_service(self, service_id: str) -> None:
        self.session.execute(
            sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(service_id, 0)))
        )

    def acquire_next_token_number(
        self,
        service_id: str,
        doctor_id: uuid.UUID,
        target_date: date,
        max_quota: Optional[int],
    ) -> int:
        """Ensure counter row exists, lock via SELECT FOR UPDATE, check quota, increment."""
        upsert_stmt = (
            pg_insert(ColaDiariaDB)
            .values(
                id=uuid.uuid4(),
                service_id=service_id,
                doctor_id=doctor_id,
                target_date=target_date,
                last_number=0,
            )
            .on_conflict_do_nothing(index_elements=["service_id", "doctor_id", "target_date"])
        )
        self.session.execute(upsert_stmt)

        counter_row = self.session.exec(
            select(ColaDiariaDB)
            .where(
                ColaDiariaDB.service_id == service_id,
                ColaDiariaDB.doctor_id == doctor_id,
                ColaDiariaDB.target_date == target_date,
            )
            .with_for_update()
        ).one()

        if max_quota is not None:
            active_count = self.session.exec(
                select(sa.func.count())
                .select_from(FichaMedicaDB)
                .where(
                    FichaMedicaDB.service_id == service_id,
                    FichaMedicaDB.doctor_id == doctor_id,
                    FichaMedicaDB.target_date == target_date,
                    FichaMedicaDB.estado != EstadoFicha.CANCELADA_POR_USUARIO.value,
                )
            ).one()

            if active_count >= max_quota:
                raise CuposAgotadosError()

        existing_max = self.session.exec(
            select(sa.func.max(FichaMedicaDB.token_number)).where(
                FichaMedicaDB.service_id == service_id,
                FichaMedicaDB.doctor_id == doctor_id,
                FichaMedicaDB.target_date == target_date,
            )
        ).one()
        counter_row.last_number = max(counter_row.last_number, existing_max or 0) + 1
        self.session.add(counter_row)
        self.session.flush()
        return counter_row.last_number

    def count_tokens_ahead(self, token: FichaMedica) -> int:
        count = self.session.exec(
            select(sa.func.count())
            .select_from(FichaMedicaDB)
            .where(
                FichaMedicaDB.service_id == token.service_id,
                FichaMedicaDB.target_date == token.target_date,
                FichaMedicaDB.estado == EstadoFicha.EN_ESPERA.value,
                FichaMedicaDB.token_number < token.token_number,
            )
        ).one()
        return int(count or 0)

    def get_queue_snapshot(
        self,
        service_id: str,
        target_date: date,
    ) -> QueueSnapshot:
        serving = self.session.exec(
            select(sa.func.max(FichaMedicaDB.token_number)).where(
                FichaMedicaDB.service_id == service_id,
                FichaMedicaDB.target_date == target_date,
                FichaMedicaDB.estado == EstadoFicha.ATENDIENDO.value,
            )
        ).one()

        if serving is None:
            serving = self.session.exec(
                select(sa.func.max(FichaMedicaDB.token_number)).where(
                    FichaMedicaDB.service_id == service_id,
                    FichaMedicaDB.target_date == target_date,
                    FichaMedicaDB.estado.in_(
                        [EstadoFicha.ATENDIDO.value, EstadoFicha.NO_ATENDIDO.value]
                    ),
                )
            ).one()

        total_issued = self.session.exec(
            select(sa.func.count())
            .select_from(FichaMedicaDB)
            .where(
                FichaMedicaDB.service_id == service_id,
                FichaMedicaDB.target_date == target_date,
                FichaMedicaDB.estado != EstadoFicha.CANCELADA_POR_USUARIO.value,
            )
        ).one()

        in_line = self.session.exec(
            select(sa.func.count())
            .select_from(FichaMedicaDB)
            .where(
                FichaMedicaDB.service_id == service_id,
                FichaMedicaDB.target_date == target_date,
                FichaMedicaDB.estado == EstadoFicha.EN_ESPERA.value,
            )
        ).one()

        return QueueSnapshot(
            service_id=service_id,
            current_serving_number=int(serving or 0),
            total_tokens_issued=int(total_issued or 0),
            tokens_in_line=int(in_line or 0),
        )

    def find_pending_alert_tokens(
        self,
        service_id: str,
        target_date: date,
    ) -> List[FichaMedica]:
        rows = self.session.exec(
            select(FichaMedicaDB).where(
                FichaMedicaDB.service_id == service_id,
                FichaMedicaDB.target_date == target_date,
                FichaMedicaDB.estado == EstadoFicha.EN_ESPERA.value,
                FichaMedicaDB.alerta_enviada.is_(False),
                FichaMedicaDB.umbral_alerta.is_not(None),
            )
        ).all()
        return [self._to_domain(row) for row in rows]


class SqlAlchemySanctionRepository(ISanctionRepository):
    """PostgreSQL implementation of ISanctionRepository."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _to_domain(row: SancionPacienteDB) -> SancionPaciente:
        return SancionPaciente(
            id=row.id,
            paciente_id=row.paciente_id,
            appointment_id=row.appointment_id,
            start_time=_as_utc(row.start_time),
            expires_at=_as_utc(row.expires_at),
            is_active=row.is_active,
            created_at=_as_utc(row.created_at),
        )

    def find_active_for_patient(
        self,
        paciente_id: uuid.UUID,
        current_time: Optional[datetime] = None,
    ) -> Optional[SancionPaciente]:
        now = _as_utc(current_time) if current_time is not None else datetime.now(timezone.utc)
        row = self.session.exec(
            select(SancionPacienteDB)
            .where(
                SancionPacienteDB.paciente_id == paciente_id,
                SancionPacienteDB.is_active.is_(True),
                SancionPacienteDB.expires_at > now,
            )
            .order_by(SancionPacienteDB.expires_at.desc())
        ).first()
        return self._to_domain(row) if row is not None else None

    def find_by_id(self, sanction_id: uuid.UUID) -> Optional[SancionPaciente]:
        row = self.session.exec(
            select(SancionPacienteDB).where(SancionPacienteDB.id == sanction_id)
        ).first()
        return self._to_domain(row) if row is not None else None

    def find_by_appointment_id(
        self,
        appointment_id: uuid.UUID,
    ) -> Optional[SancionPaciente]:
        row = self.session.exec(
            select(SancionPacienteDB).where(
                SancionPacienteDB.appointment_id == appointment_id
            )
        ).first()
        return self._to_domain(row) if row is not None else None

    def save(self, sanction: SancionPaciente) -> None:
        db_row = self.session.exec(
            select(SancionPacienteDB).where(SancionPacienteDB.id == sanction.id)
        ).first()
        if db_row is None:
            db_row = SancionPacienteDB(
                id=sanction.id,
                paciente_id=sanction.paciente_id,
                appointment_id=sanction.appointment_id,
                start_time=_as_utc(sanction.start_time),
                expires_at=_as_utc(sanction.expires_at),
                is_active=sanction.is_active,
                created_at=_as_utc(sanction.created_at),
            )
            self.session.add(db_row)
        else:
            db_row.expires_at = _as_utc(sanction.expires_at)
            db_row.is_active = sanction.is_active
        try:
            self.session.flush()
        except IntegrityError as exc:
            self.session.rollback()
            raise DuplicateSanctionEventError() from exc


class SqlAlchemyAppealRepository(IAppealRepository):
    """PostgreSQL implementation of IAppealRepository."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _to_domain(row: ImpugnacionSancionDB) -> ImpugnacionSancion:
        return ImpugnacionSancion(
            id=row.id,
            sancion_id=row.sancion_id,
            paciente_id=row.paciente_id,
            motivo=row.motivo,
            evidencia_url=row.evidencia_url,
            estado=EstadoImpugnacion(row.estado),
            motivo_rechazo=row.motivo_rechazo,
            resolved_at=_as_utc(row.resolved_at) if row.resolved_at else None,
            created_at=_as_utc(row.created_at),
        )

    def save(self, appeal: ImpugnacionSancion) -> None:
        db_row = self.session.exec(
            select(ImpugnacionSancionDB).where(ImpugnacionSancionDB.id == appeal.id)
        ).first()
        if db_row is None:
            db_row = ImpugnacionSancionDB(
                id=appeal.id,
                sancion_id=appeal.sancion_id,
                paciente_id=appeal.paciente_id,
                motivo=appeal.motivo,
                evidencia_url=appeal.evidencia_url,
                estado=appeal.estado.value,
                motivo_rechazo=appeal.motivo_rechazo,
                resolved_at=(
                    _as_utc(appeal.resolved_at) if appeal.resolved_at else None
                ),
                created_at=_as_utc(appeal.created_at),
            )
            self.session.add(db_row)
        else:
            db_row.estado = appeal.estado.value
            db_row.motivo_rechazo = appeal.motivo_rechazo
            db_row.resolved_at = (
                _as_utc(appeal.resolved_at) if appeal.resolved_at else None
            )
        try:
            self.session.flush()
        except IntegrityError as exc:
            self.session.rollback()
            raise ImpugnacionDuplicadaError() from exc

    def find_by_id(self, appeal_id: uuid.UUID) -> Optional[ImpugnacionSancion]:
        row = self.session.exec(
            select(ImpugnacionSancionDB).where(ImpugnacionSancionDB.id == appeal_id)
        ).first()
        return self._to_domain(row) if row is not None else None

    def find_pending_by_sanction(
        self,
        sancion_id: uuid.UUID,
    ) -> Optional[ImpugnacionSancion]:
        row = self.session.exec(
            select(ImpugnacionSancionDB).where(
                ImpugnacionSancionDB.sancion_id == sancion_id,
                ImpugnacionSancionDB.estado
                == EstadoImpugnacion.PENDIENTE_DE_REVISION.value,
            )
        ).first()
        return self._to_domain(row) if row is not None else None

    def list_patient_names(self, patient_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
        if not patient_ids:
            return {}
        statement = (
            select(DbUser.id, DbUser.full_name, DbPersona.first_name, DbPersona.last_name)
            .outerjoin(DbPersona, DbUser.persona_id == DbPersona.id)
            .where(DbUser.id.in_(patient_ids))
        )
        names = {}
        for user_id, full_name, first_name, last_name in self.session.exec(statement):
            name = (full_name or "").strip() or " ".join(filter(None, (first_name, last_name))).strip()
            if name:
                names[user_id] = name
        return names

    def list_pending(self) -> List[ImpugnacionSancion]:
        rows = self.session.exec(
            select(ImpugnacionSancionDB)
            .where(
                ImpugnacionSancionDB.estado
                == EstadoImpugnacion.PENDIENTE_DE_REVISION.value
            )
            .order_by(ImpugnacionSancionDB.created_at.asc())
        ).all()
        return [self._to_domain(row) for row in rows]


    def list_history(self, estado: Optional[EstadoImpugnacion]) -> List[ImpugnacionSancion]:
        appeal = ImpugnacionSancionDB
        statement = select(appeal).order_by(appeal.created_at.desc(), appeal.id)
        if estado is not None:
            statement = statement.where(appeal.estado == estado.value)
        return [self._to_domain(row) for row in self.session.exec(statement)]

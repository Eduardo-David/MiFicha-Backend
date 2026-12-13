from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import or_
from sqlmodel import Session, select

from src.features.appointments.application.ports import SlotAllocation
from src.features.appointments.data.models import FichaMedicaDB
from src.features.appointments.data.repositories import SqlAlchemyTokenRepository
from src.features.appointments.domain.exceptions import CallOutsideScheduleError, CuposAgotadosError, HorarioFechaNoDisponibleError
from src.features.appointments.domain.models import DEFAULT_CONSULTATION_MINUTES, EstadoFicha, FichaMedica
from src.features.services.data.models import HorarioAtencionDB, ScheduleDateOverrideDB, ServicioMedicoDB
from src.features.services.domain.calendar import HOSPITAL_TZ
from src.features.services.domain.models import DayOfWeekEnum, Shift
from src.features.users.data.models import User

SEARCH_DAYS = 5


class ScheduleBlockNotFound(Exception):
    pass


class RescheduleConflict(Exception):
    pass


@dataclass
class DatedBlock:
    block: HorarioAtencionDB
    day: date
    override: ScheduleDateOverrideDB | None
    tokens: list[FichaMedicaDB] = field(default_factory=list)

    @property
    def turno(self) -> Shift:
        return Shift.from_start_time(self.block.start_time)

    @property
    def blocked(self) -> bool:
        return self.override is not None and self.override.is_blocked

    @property
    def capacity(self) -> int:
        return self.block.max_tokens + (self.override.extra_capacity if self.override else 0)

    @property
    def occupied(self) -> int:
        return sum(token.estado != EstadoFicha.CANCELADA_POR_USUARIO.value for token in self.tokens)

    @property
    def free(self) -> int:
        return 0 if self.blocked else max(0, self.capacity - self.occupied)

    def estimated_time(self) -> datetime:
        start = datetime.combine(self.day, self.block.start_time, HOSPITAL_TZ).astimezone(timezone.utc)
        end = datetime.combine(self.day, self.block.end_time, HOSPITAL_TZ).astimezone(timezone.utc)
        used = {
            token.estimated_time if token.estimated_time.tzinfo else token.estimated_time.replace(tzinfo=timezone.utc)
            for token in self.tokens if token.estado != EstadoFicha.CANCELADA_POR_USUARIO.value
        }
        interval = timedelta(minutes=DEFAULT_CONSULTATION_MINUTES)
        estimate = start + interval * self.occupied
        while estimate < end and estimate in used:
            estimate += interval
        if estimate >= end:
            estimate = end - timedelta(seconds=1)
            while estimate in used:
                estimate += timedelta(microseconds=1)
        return estimate


class DatedSchedules:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.tokens = SqlAlchemyTokenRepository(session)

    def _load_blocks(
        self, service_id: str, first: date, last: date,
        doctor_id: UUID | None = None, *, lock: bool = False,
    ) -> tuple[list[DatedBlock], list[FichaMedicaDB]]:
        block = HorarioAtencionDB
        statement = (
            select(block)
            .join(User, block.doctor_id == User.id)
            .join(ServicioMedicoDB, block.service_id == ServicioMedicoDB.id)
            .where(
                block.service_id == service_id, block.is_active.is_(True),
                User.role == "doctor", User.is_active.is_(True), ServicioMedicoDB.is_active.is_(True),
                or_(User.especialidad_id == service_id, User.especialidad_id.is_(None)),
            )
            .order_by(block.start_time, block.doctor_id, block.id)
        )
        if doctor_id is not None:
            statement = statement.where(block.doctor_id == doctor_id)
        if lock:
            statement = statement.with_for_update(of=block)
        weekly = self.session.exec(statement).all()
        if not weekly:
            return [], []
        overrides = {
            (row.schedule_id, row.target_date): row
            for row in self.session.exec(
                select(ScheduleDateOverrideDB).where(
                    ScheduleDateOverrideDB.schedule_id.in_([row.id for row in weekly]),
                    ScheduleDateOverrideDB.target_date.between(first, last),
                )
            )
        }
        groups = defaultdict(list)
        for offset in range((last - first).days + 1):
            day = first + timedelta(days=offset)
            weekday = list(DayOfWeekEnum)[day.weekday()].value
            for row in weekly:
                if (
                    row.day_of_week == weekday
                    and (row.effective_from is None or day >= row.effective_from)
                    and (row.effective_until is None or day < row.effective_until)
                ):
                    groups[(row.doctor_id, day)].append(DatedBlock(row, day, overrides.get((row.id, day))))

        token = FichaMedicaDB
        query = select(token).where(
            token.service_id == service_id,
            token.doctor_id.in_({row.doctor_id for row in weekly}),
            token.target_date.between(first, last),
        ).order_by(token.target_date, token.doctor_id, token.token_number)
        if lock:
            query = query.with_for_update()
        unmatched = []
        for row in self.session.exec(query):
            candidates = groups[(row.doctor_id, row.target_date)]
            slot = self._identify_block(candidates, row)
            if slot is not None:
                slot.tokens.append(row)
            elif row.estado != EstadoFicha.CANCELADA_POR_USUARIO.value:
                unmatched.append(row)
        return [slot for group in groups.values() for slot in group], unmatched

    @staticmethod
    def _identify_block(candidates: list[DatedBlock], token: FichaMedicaDB) -> DatedBlock | None:
        if token.schedule_id is not None:
            return next((slot for slot in candidates if slot.block.id == token.schedule_id), None)
        if len(candidates) == 1:
            return candidates[0]
        # Legacy numbers were sequential across all blocks for the doctor and date.
        ordinal = token.token_number
        for slot in candidates:
            if ordinal <= slot.block.max_tokens:
                return slot
            ordinal -= slot.block.max_tokens
        return None

    def availability(
        self, service_id: str, doctor_id: UUID, day: date, turno: Shift | None,
        *, include_blocked: bool = True,
    ) -> dict:
        slots, unmatched = self._load_blocks(service_id, day, day, doctor_id)
        slots = [slot for slot in slots if include_blocked or not slot.blocked]
        return self._availability_result(service_id, doctor_id, day, turno, slots, bool(unmatched))

    def available_doctors(self, service_id: str, day: date, turno: Shift) -> list[dict]:
        slots, unmatched = self._load_blocks(service_id, day, day)
        groups = defaultdict(list)
        for slot in slots:
            if not slot.blocked and slot.turno == turno:
                groups[slot.block.doctor_id].append(slot)
        unknown = {row.doctor_id for row in unmatched}
        results = [
            self._availability_result(service_id, doctor, day, turno, blocks, doctor in unknown)
            for doctor, blocks in groups.items()
        ]
        available = [row for row in results if row["available"]]
        if not available:
            return []
        names = dict(self.session.exec(
            select(User.id, User.full_name).where(User.id.in_([row["doctor_id"] for row in available]))
        ).all())
        return [{**row, "doctor_name": names.get(row["doctor_id"])} for row in available]

    @staticmethod
    def _availability_result(
        service_id: str, doctor_id: UUID, day: date, turno: Shift | None,
        slots: list[DatedBlock], unmatched: bool,
    ) -> dict:
        slots = [slot for slot in slots if turno is None or slot.turno == turno]
        return {
            "doctor_id": doctor_id, "service_id": service_id, "target_date": day,
            "turno": turno,
            "available": day >= datetime.now(HOSPITAL_TZ).date() and not unmatched and any(slot.free for slot in slots),
            "free_tokens": sum(slot.free for slot in slots) if not unmatched and day >= datetime.now(HOSPITAL_TZ).date() else 0,
            "blocks": [
                {
                    "schedule_id": slot.block.id, "turno": slot.turno,
                    "start_time": slot.block.start_time, "end_time": slot.block.end_time,
                    "is_blocked": slot.blocked, "max_tokens": slot.capacity,
                    "base_max_tokens": slot.block.max_tokens,
                    "extra_capacity": slot.capacity - slot.block.max_tokens,
                    "active_tokens": slot.occupied,
                    "free_tokens": slot.free if not unmatched and day >= datetime.now(HOSPITAL_TZ).date() else 0,
                }
                for slot in slots
            ],
        }

    def validate_call_window(self, token: FichaMedica, current_time: datetime | None) -> None:
        now = current_time or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        local = now.astimezone(HOSPITAL_TZ)
        if local.date() != token.target_date:
            raise CallOutsideScheduleError("Solo puede llamar en la fecha programada de la ficha")
        slots, _ = self._load_blocks(token.service_id, token.target_date, token.target_date, token.doctor_id)
        slot = next((item for item in slots if any(row.id == token.id for row in item.tokens)), None)
        if slot is None or slot.blocked:
            raise CallOutsideScheduleError("El bloque de la ficha no esta habilitado")
        if not slot.block.start_time <= local.time() < slot.block.end_time:
            raise CallOutsideScheduleError("Solo puede llamar dentro del horario del bloque de la ficha")

    def reserve_slot(
        self, service_id: str, doctor_id: UUID, day: date, turno: Shift | None, schedule_id: str | None,
    ) -> SlotAllocation:
        if day < datetime.now(HOSPITAL_TZ).date():
            raise HorarioFechaNoDisponibleError("La fecha programada ya paso")
        slots, unmatched = self._load_blocks(service_id, day, day, doctor_id, lock=True)
        slots = [
            slot for slot in slots
            if not slot.blocked and (turno is None or slot.turno == turno)
            and (schedule_id is None or slot.block.id == schedule_id)
        ]
        if not slots or unmatched:
            raise HorarioFechaNoDisponibleError("No hay un bloque habilitado para ese turno y fecha")
        for slot in slots:
            if slot.free:
                return self._allocate(service_id, slot)
        raise CuposAgotadosError()

    def _allocate(self, service_id: str, slot: DatedBlock) -> SlotAllocation:
        number = self.tokens.acquire_next_token_number(service_id, slot.block.doctor_id, slot.day, None)
        return SlotAllocation(slot.block.id, slot.turno, number, slot.estimated_time())

    def _override(self, slot: DatedBlock) -> ScheduleDateOverrideDB:
        if slot.override is None:
            slot.override = ScheduleDateOverrideDB(schedule_id=slot.block.id, target_date=slot.day)
            self.session.add(slot.override)
        return slot.override

    def reschedule(self, actor: User, schedule_id: str, day: date) -> dict:
        if day < datetime.now(HOSPITAL_TZ).date() or day > date.max - timedelta(days=SEARCH_DAYS):
            raise RescheduleConflict("La fecha origen debe ser hoy o posterior y permitir evaluar cinco dias")
        source_block = self.session.get(HorarioAtencionDB, schedule_id)
        if source_block is None:
            raise ScheduleBlockNotFound()
        if actor.role != "admin" and actor.id != source_block.doctor_id:
            raise PermissionError()
        service_id = source_block.service_id
        self.tokens.lock_service(service_id)
        slots, unmatched = self._load_blocks(service_id, day, day + timedelta(days=SEARCH_DAYS), lock=True)
        source = next((slot for slot in slots if slot.day == day and slot.block.id == schedule_id), None)
        if source is None:
            raise ScheduleBlockNotFound()
        if source.blocked:
            raise RescheduleConflict("El bloque ya esta cancelado para esa fecha")
        if any(token.target_date == day and token.doctor_id == source.block.doctor_id for token in unmatched):
            raise RescheduleConflict("Hay fichas antiguas que no se pueden vincular con certeza a un bloque")
        if any(token.estado == EstadoFicha.ATENDIENDO.value for token in source.tokens):
            raise RescheduleConflict("El bloque tiene una ficha en atencion")

        pending = deque(token for token in source.tokens if token.estado == EstadoFicha.EN_ESPERA.value)
        unknown_destinations = {(token.doctor_id, token.target_date) for token in unmatched}
        destinations = [
            slot for slot in slots if slot.day > day and not slot.blocked
            and (slot.block.doctor_id, slot.day) not in unknown_destinations
        ]
        if pending and not destinations:
            raise RescheduleConflict("No hay bloques disponibles en los proximos 5 dias")

        self._override(source).is_blocked = True
        moves = []
        now = datetime.now(timezone.utc)
        normal_slots = sorted(destinations, key=lambda slot: slot.block.doctor_id != source.block.doctor_id)
        for slot in normal_slots:
            for _ in range(min(len(pending), slot.free)):
                moves.append(self._move(service_id, pending.popleft(), slot, now))

        while pending:
            for slot in destinations:
                if not pending:
                    break
                override = self._override(slot)
                override.extra_capacity += 1
                if slot.free:
                    moves.append(self._move(service_id, pending.popleft(), slot, now))

        result = {
            "schedule_id": schedule_id, "service_id": service_id, "doctor_id": source_block.doctor_id,
            "target_date": day, "turno": source.turno, "is_blocked": True,
            "rescheduled_count": len(moves), "tokens": moves,
        }
        self.session.commit()
        return result

    def _move(self, service_id: str, token: FichaMedicaDB, slot: DatedBlock, now: datetime) -> dict:
        allocation = self._allocate(service_id, slot)
        token.schedule_id = allocation.schedule_id
        token.turno = allocation.turno.value
        token.token_number = allocation.token_number
        token.estimated_time = allocation.estimated_time
        token.target_date = slot.day
        token.doctor_id = slot.block.doctor_id
        token.reagendado = True
        token.rescheduled_at = token.updated_at = now
        token.alerta_enviada = False
        slot.tokens.append(token)
        self.session.add(token)
        return {
            "token_id": token.id, "doctor_id": token.doctor_id, "schedule_id": token.schedule_id,
            "target_date": token.target_date, "turno": token.turno, "token_number": token.token_number,
            "estimated_time": token.estimated_time, "status": token.estado,
            "reagendado": True, "rescheduled_at": now,
        }

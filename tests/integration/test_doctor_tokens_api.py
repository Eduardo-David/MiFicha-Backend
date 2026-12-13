from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from src.core.database import get_session
from src.features.appointments.data.models import FichaMedicaDB
from src.features.services.data.models import ServicioMedicoDB
from src.features.users.data.auth.jwt_service import PyJWTTokenService
from src.features.users.data.models import Persona, User
from src.main import app

ENDPOINT = "/api/v1/appointments/doctor/tokens"
SAMPLE_DATE = date(2026, 12, 10)
FIRST_TOKEN = UUID("b2257f1c-e760-4396-834f-36450b25a9ec")


@pytest.fixture
def doctor_tokens():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    service_id, other_service_id = str(uuid4()), str(uuid4())
    doctor_id, other_doctor_id, unassigned_id, inactive_id = (uuid4() for _ in range(4))
    patient_id, anonymous_patient_id = uuid4(), uuid4()
    persona_id = uuid4()
    now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)

    def ficha(
        number,
        *,
        doctor=doctor_id,
        service=service_id,
        target_date=SAMPLE_DATE,
        state="EN_ESPERA",
        patient=patient_id,
        token_id=None,
    ):
        values = {"id": token_id} if token_id else {}
        called = now + timedelta(minutes=20) if state == "ATENDIENDO" else None
        return FichaMedicaDB(
            **values,
            token_number=number,
            doctor_id=doctor,
            service_id=service,
            target_date=target_date,
            paciente_id=patient,
            estado=state,
            estimated_time=now + timedelta(minutes=15),
            called_at=called,
            tolerance_expires_at=called + timedelta(minutes=10) if called else None,
            created_at=now,
            updated_at=now,
        )

    def user(user_id, *, role="doctor", service=None, active=True, persona=None):
        return User(
            id=user_id, email=f"{user_id}@example.com", password_hash="unused",
            role=role, especialidad_id=service, is_active=active, persona_id=persona,
        )

    with Session(engine) as session:
        session.add_all([
            ServicioMedicoDB(id=service_id, nombre="Pediatria", descripcion="Consulta", requisitos="CI"),
            ServicioMedicoDB(id=other_service_id, nombre="Cardiologia", descripcion="Consulta", requisitos="CI"),
            Persona(id=persona_id, first_name="Ana", last_name="Perez", identity_card="12345678", phone="71234567"),
            user(doctor_id, service=service_id),
            user(other_doctor_id, service=service_id),
            user(unassigned_id),
            user(inactive_id, service=service_id, active=False),
            user(patient_id, role="patient", persona=persona_id),
            user(anonymous_patient_id, role="patient"),
            ficha(2, state="ATENDIENDO", patient=anonymous_patient_id),
            ficha(1, token_id=FIRST_TOKEN),
            ficha(3, state="ATENDIDO"),
            ficha(4, state="NO_ATENDIDO"),
            ficha(5, state="CANCELADA_POR_USUARIO"),
            ficha(6, service=other_service_id),
            ficha(7, doctor=other_doctor_id),
            ficha(8, target_date=SAMPLE_DATE + timedelta(days=1)),
            ficha(9, doctor=unassigned_id),
        ])
        session.commit()

    def session_dependency():
        with Session(engine) as session:
            yield session

    def headers(user_id):
        token = PyJWTTokenService().create_access_token({"sub": str(user_id)})
        return {"Authorization": f"Bearer {token}"}

    app.dependency_overrides[get_session] = session_dependency
    try:
        yield (
            TestClient(app), headers(doctor_id), headers(patient_id), headers(inactive_id),
            headers(unassigned_id),
        )
    finally:
        app.dependency_overrides.pop(get_session)
        engine.dispose()


def test_doctor_queue_is_scoped_and_returns_patient_details(doctor_tokens):
    client, doctor, *_ = doctor_tokens
    response = client.get(ENDPOINT, params={"target_date": SAMPLE_DATE}, headers=doctor)
    assert response.status_code == 200
    rows = response.json()
    assert [item["token_number"] for item in rows] == [1, 2, 3, 4, 5]
    assert [item["status"] for item in rows] == [
        "EN_ESPERA", "ATENDIENDO", "ATENDIDO", "NO_ATENDIDO", "CANCELADA_POR_USUARIO",
    ]
    assert rows[0] == {
        "token_id": str(FIRST_TOKEN),
        "token_number": 1,
        "status": "EN_ESPERA",
        "target_date": "2026-12-10",
        "estimated_time": "2026-12-10T12:15:00Z",
        "patient_name": "Ana Perez",
        "identity_card": "12345678",
        "phone": "71234567",
        "created_at": "2026-12-10T12:00:00Z",
        "called_at": None,
        "tolerance_expires_at": None,
        "completed_at": None,
        "doctor_id": rows[0]["doctor_id"],
        "schedule_id": None,
        "turno": None,
        "reagendado": False,
        "rescheduled_at": None,
    }
    assert rows[1]["patient_name"] is None
    assert rows[1]["identity_card"] is None
    assert rows[1]["phone"] is None
    assert rows[1]["called_at"] == "2026-12-10T12:20:00Z"
    assert rows[1]["tolerance_expires_at"] == "2026-12-10T12:30:00Z"


def test_doctor_queue_filters_status_and_defaults_to_bolivian_day(doctor_tokens, monkeypatch):
    from src.features.appointments.presentation import routes

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            utc = datetime(2026, 12, 11, 2, tzinfo=timezone.utc)
            return utc.astimezone(tz)

    monkeypatch.setattr(routes, "datetime", FixedClock)
    client, doctor, *_ = doctor_tokens
    response = client.get(ENDPOINT, params={"status": "ATENDIENDO"}, headers=doctor)
    assert response.status_code == 200
    assert [item["token_number"] for item in response.json()] == [2]
    assert response.json()[0]["target_date"] == SAMPLE_DATE.isoformat()
    assert client.get(ENDPOINT, params={"target_date": "2026-12-12"}, headers=doctor).json() == []


def test_doctor_queue_requires_active_doctor_and_valid_filters(doctor_tokens):
    client, doctor, patient, inactive, unassigned = doctor_tokens
    params = {"target_date": SAMPLE_DATE}
    assert client.get(ENDPOINT).status_code == 401
    assert client.get(ENDPOINT, headers={"Authorization": "Bearer invalid"}).status_code == 401
    assert client.get(ENDPOINT, headers=inactive).status_code == 401
    assert client.get(ENDPOINT, headers=patient).status_code == 403
    assert client.get(ENDPOINT, params=params, headers=unassigned).json() == []
    assert client.get(ENDPOINT, params={"status": "LLAMADO"}, headers=doctor).status_code == 422
    assert client.get(ENDPOINT, params={"target_date": "2026-02-30"}, headers=doctor).status_code == 422

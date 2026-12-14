from datetime import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from src.core.database import get_session
from src.features.services.data.models import HorarioAtencionDB, ServicioMedicoDB
from src.features.users.data.auth.bcrypt_hasher import BcryptPasswordHasher
from src.features.users.data.auth.jwt_service import PyJWTTokenService
from src.features.users.data.models import User
from src.main import app

OLD_PASSWORD = "Temporal123!"
NEW_PASSWORD = "Definitiva123!"


@pytest.fixture
def staff_client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    service_id, other_service_id = str(uuid4()), str(uuid4())
    doctor_id, admin_id, patient_id = uuid4(), uuid4(), uuid4()
    password_hash = BcryptPasswordHasher().hash(OLD_PASSWORD)
    with Session(engine) as session:
        session.add_all([
            ServicioMedicoDB(id=service_id, nombre="Pediatria", descripcion="Consulta", requisitos="CI"),
            ServicioMedicoDB(id=other_service_id, nombre="Cardiologia", descripcion="Consulta", requisitos="CI"),
            User(id=doctor_id, email="doctor@example.com", password_hash=password_hash,
                 role="doctor", full_name="Ana Perez", especialidad_id=service_id,
                 consultorio="A-01", must_change_password=True),
            User(id=admin_id, email="admin@example.com", password_hash=password_hash, role="admin"),
            User(id=patient_id, email="patient@example.com", password_hash=password_hash, role="patient"),
        ])
        session.add(HorarioAtencionDB(
            service_id=service_id, doctor_id=doctor_id, day_of_week="MONDAY",
            start_time=time(8), end_time=time(9), max_tokens=2,
        ))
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
            TestClient(app), headers(doctor_id), headers(admin_id), headers(patient_id),
            doctor_id, service_id, other_service_id,
        )
    finally:
        app.dependency_overrides.pop(get_session)
        engine.dispose()


def test_staff_profile_details_and_partial_edits(staff_client):
    client, doctor, admin, patient, doctor_id, service_id, _ = staff_client
    assert client.get("/api/v1/auth/me", headers=patient).status_code == 403
    assert client.get("/api/v1/auth/me", headers=admin).json()["role"] == "admin"

    initial = client.get("/api/v1/auth/me", headers=doctor).json()
    assert initial["full_name"] == "Ana Perez"
    assert initial["doctor_id"] == str(doctor_id)
    assert initial["service_id"] == service_id
    assert initial["consultorio"] == "A-01"
    assert initial["identity_card"] is None

    url = "/api/v1/users/me"
    phone = client.put(url, headers=doctor, json={"phone": "71234567"})
    assert phone.status_code == 200
    assert phone.json()["phone"] == "71234567"
    assert phone.json()["identity_card"] is None
    assert (phone.json()["first_name"], phone.json()["last_name"]) == ("Ana", "Perez")
    assert client.put(url, headers=doctor, json={"especialidad_id": str(uuid4())}).status_code == 422

    email = {"email": "updated@example.com"}
    assert client.put(url, headers=doctor, json=email).status_code == 401
    assert client.put(url, headers=doctor, json={
        "email": "admin@example.com", "current_password": OLD_PASSWORD,
    }).status_code == 409
    updated = client.put(url, headers=doctor, json={
        **email, "current_password": OLD_PASSWORD, "identity_card": "12345678",
        "full_name": "Ana Maria Perez",
    })
    assert updated.status_code == 200
    assert updated.json()["identity_card"] == "12345678"
    assert updated.json()["full_name"] == "Ana Maria Perez"
    assert (updated.json()["first_name"], updated.json()["last_name"]) == ("Ana", "Maria Perez")
    admin_profile = client.put(url, headers=admin, json={
        "full_name": "Lucia Lopez", "identity_card": "76543210", "phone": "61234567",
    })
    assert admin_profile.status_code == 200
    assert (admin_profile.json()["first_name"], admin_profile.json()["last_name"]) == ("Lucia", "Lopez")
    assert admin_profile.json()["birth_date"] is None
    assert client.put(url, headers=admin, json={"phone": "51234567"}).status_code == 422
    assert updated.json()["email"] == email["email"]
    assert updated.json()["phone"] == "71234567"
    assert client.put(url, headers=admin, json={"identity_card": "12345678"}).status_code == 409
    assert client.get("/api/v1/usuarios/perfil", headers=doctor).json() == updated.json()


@pytest.mark.parametrize("role", ["doctor", "admin", "patient"])
def test_authenticated_user_can_change_password(staff_client, role):
    client, doctor, admin, patient, _, _, _ = staff_client
    headers = {"doctor": doctor, "admin": admin, "patient": patient}[role]
    email = f"{role}@example.com"
    change = "/api/v1/auth/change-password"
    request = {"current_password": OLD_PASSWORD, "new_password": NEW_PASSWORD}
    assert client.post(change, headers=headers, json={**request, "current_password": "wrong"}).status_code == 401
    for invalid in (
        {"new_password": "short"},
        {"new_password": OLD_PASSWORD},
        {"new_password": "x" * 73},
        {"confirm_password": "Different123!"},
    ):
        assert client.post(change, headers=headers, json={**request, **invalid}).status_code == 422
    changed = client.post(change, headers=headers, json={**request, "confirm_password": NEW_PASSWORD})
    assert changed.status_code == 200
    assert changed.json()["must_change_password"] is False
    if role != "patient":
        assert client.get("/api/v1/auth/me", headers=headers).json()["must_change_password"] is False

    login = "/api/v1/auth/login"
    assert client.post(login, json={"email": email, "password": OLD_PASSWORD}).status_code == 401
    signed_in = client.post(login, json={"email": email, "password": NEW_PASSWORD})
    assert signed_in.status_code == 200
    assert signed_in.json()["must_change_password"] is False


def test_admin_can_reassign_doctor_and_keep_recurring_hours(staff_client):
    client, doctor, admin, _, doctor_id, _, new_service_id = staff_client
    assignment = f"/api/v1/admin/users/{doctor_id}/assignment"
    request = {"especialidad_id": new_service_id, "consultorio": "B-02"}
    assert client.patch(assignment, headers=doctor, json=request).status_code == 403
    assert client.patch(assignment, headers=admin, json={"especialidad_id": str(uuid4())}).status_code == 422

    updated = client.patch(assignment, headers=admin, json=request)
    assert updated.status_code == 200
    assert updated.json()["especialidad_id"] == new_service_id
    assert updated.json()["consultorio"] == "B-02"
    profile = client.get("/api/v1/auth/me", headers=doctor).json()
    assert profile["service_id"] == new_service_id
    assert profile["consultorio"] == "B-02"

    schedules = client.get(f"/api/v1/doctors/schedules/{doctor_id}", headers=doctor).json()
    assert schedules["service_id"] == new_service_id
    assert schedules["schedules"][0]["start_time"] == "08:00:00"


@pytest.mark.parametrize("is_admin", [False, True])
def test_staff_can_change_or_clear_own_consultorio(staff_client, is_admin):
    client, doctor, admin, patient, _, _, _ = staff_client
    headers, other = (admin, doctor) if is_admin else (doctor, admin)
    other_room = client.get("/api/v1/auth/me", headers=other).json()["consultorio"]
    url = "/api/v1/users/me"

    updated = client.put(url, headers=headers, json={"consultorio": "  B-12  "})
    assert updated.status_code == 200
    assert updated.json()["consultorio"] == "B-12"
    assert updated.json()["identity_card"] is None
    assert updated.json()["birth_date"] is None

    partial = client.put(url, headers=headers, json={"phone": "71234567"})
    assert partial.status_code == 200
    assert partial.json()["consultorio"] == "B-12"
    assert client.get("/api/v1/auth/me", headers=other).json()["consultorio"] == other_room
    assert client.put(url, headers=patient, json={"consultorio": "A-10"}).status_code == 403
    assert client.put(url, headers=headers, json={"consultorio": "x" * 65}).status_code == 422

    for empty in ("   ", None):
        client.put(url, headers=headers, json={"consultorio": "B-12"})
        cleared = client.put(url, headers=headers, json={"consultorio": empty})
        assert cleared.status_code == 200
        assert cleared.json()["consultorio"] is None
        assert client.get("/api/v1/auth/me", headers=headers).json()["consultorio"] is None

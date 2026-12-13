from datetime import datetime, time, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session

from src.core.database import engine, get_session
from src.features.appointments.data.models import FichaMedicaDB
from src.features.services.data.dated_schedules import HOSPITAL_TZ
from src.features.services.data.models import HorarioAtencionDB, ServicioMedicoDB
from src.features.users.data.auth.jwt_service import PyJWTTokenService
from src.features.users.data.models import User
from src.main import app


@pytest.fixture
def dated_api():
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            for name in (
                "user", "servicio_medico", "horario_atencion", "ficha_medica",
                "cola_diaria", "schedule_date_override", "sancion_paciente",
            ):
                connection.execute(text(f'CREATE TEMP TABLE "{name}" (LIKE public."{name}" INCLUDING ALL)'))

            def get_test_session():
                with Session(connection, join_transaction_mode="create_savepoint") as session:
                    yield session

            app.dependency_overrides[get_session] = get_test_session
            service_id = str(uuid4())
            doctor_id, alternate_id = uuid4(), uuid4()
            patient_ids = [uuid4() for _ in range(8)]
            monday = datetime.now(HOSPITAL_TZ).date()
            monday += timedelta(days=(7 - monday.weekday()) % 7 + 7)

            def block(doctor, weekday, start, end, quota):
                return HorarioAtencionDB(
                    id=str(uuid4()), service_id=service_id, doctor_id=doctor,
                    day_of_week=weekday, start_time=time(start), end_time=time(end),
                    max_tokens=quota,
                )

            morning = block(doctor_id, "MONDAY", 9, 10, 2)
            source = block(doctor_id, "MONDAY", 14, 17, 6)
            same = block(doctor_id, "WEDNESDAY", 11, 12, 1)
            other = block(alternate_id, "TUESDAY", 9, 10, 1)
            token_ids = [uuid4() for _ in range(6)]
            with Session(connection, join_transaction_mode="create_savepoint") as session:
                session.add(ServicioMedicoDB(id=service_id, nombre="Pediatria", descripcion="Consulta general", requisitos="CI"))
                for user_id, role in [
                    (doctor_id, "doctor"), (alternate_id, "doctor"),
                    *((patient_id, "patient") for patient_id in patient_ids),
                ]:
                    session.add(User(
                        id=user_id, role=role, email=f"{user_id}@example.com", password_hash="unused",
                        especialidad_id=service_id if role == "doctor" else None,
                    ))
                session.add_all([morning, source, same, other])
                for index, token_id in enumerate(token_ids):
                    session.add(FichaMedicaDB(
                        id=token_id, service_id=service_id, doctor_id=doctor_id,
                        paciente_id=patient_ids[index], target_date=monday, token_number=index + 1,
                        estimated_time=datetime.combine(monday, time(18), timezone.utc),
                        estado="EN_ESPERA", schedule_id=source.id, turno="TARDE",
                    ))
                session.commit()
                data = {
                    "service_id": service_id, "doctor_id": doctor_id, "alternate_id": alternate_id,
                    "source_id": source.id, "morning_id": morning.id, "same_id": same.id,
                    "other_id": other.id, "day": monday, "tokens": token_ids,
                    "patient_id": patient_ids[-1], "moved_patient_id": patient_ids[0],
                    "second_patient_id": patient_ids[-2],
                }
            yield TestClient(app), connection, data
        finally:
            app.dependency_overrides.pop(get_session, None)
            transaction.rollback()


def headers(user_id):
    token = PyJWTTokenService().create_access_token({"sub": str(user_id)})
    return {"Authorization": f"Bearer {token}"}


def test_dated_reschedule_prioritizes_doctor_then_repeats_overflow(dated_api):
    client, connection, data = dated_api
    prefix = "/api/v1/doctors/schedules"
    url = f"{prefix}/{data['source_id']}/reschedule"
    doctor = headers(data["doctor_id"])
    payload = {"target_date": str(data["day"])}
    assert client.post(url, json=payload, headers=headers(data["alternate_id"])).status_code == 403
    result = client.post(url, json=payload, headers=doctor)
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["is_blocked"] and body["rescheduled_count"] == 6
    assert [item["schedule_id"] for item in body["tokens"]] == [
        data["same_id"], data["other_id"], data["other_id"], data["same_id"], data["other_id"], data["same_id"],
    ]
    assert [item["token_id"] for item in body["tokens"]] == list(map(str, data["tokens"]))
    assert all(item["reagendado"] and item["status"] == "EN_ESPERA" for item in body["tokens"])
    assert client.post(url, json=payload, headers=doctor).status_code == 409

    availability = f"{prefix}/{data['doctor_id']}/availability"
    params = {"service_id": data["service_id"], **payload}
    blocks = client.get(availability, params=params, headers=doctor).json()["blocks"]
    assert [(item["turno"], item["is_blocked"], item["free_tokens"]) for item in blocks] == [
        ("MA\u00d1ANA", False, 2), ("TARDE", True, 0),
    ]
    destination = client.get(
        availability, params={**params, "target_date": str(data["day"] + timedelta(days=2))}, headers=doctor,
    ).json()["blocks"][0]
    assert (destination["base_max_tokens"], destination["extra_capacity"], destination["free_tokens"]) == (1, 2, 0)
    assert connection.execute(text("SELECT count(*) FROM pg_temp.sancion_paciente")).scalar_one() == 0
    my_tokens = client.get("/api/v1/appointments/mi-fichas", headers=headers(data["moved_patient_id"]))
    assert my_tokens.status_code == 200
    [moved] = my_tokens.json()
    assert moved["id"] == str(data["tokens"][0]) and moved["reagendado"]
    assert moved["target_date"] == str(data["day"] + timedelta(days=2))
    for key in ("doctor_id", "schedule_id", "token_number", "turno"):
        assert moved[key] == body["tokens"][0][key]


    reserve = {
        "doctor_id": str(data["doctor_id"]), "service_id": data["service_id"], **payload,
        "schedule_id": data["source_id"],
    }
    patient = headers(data["patient_id"])
    assert client.post("/api/v1/appointments/tokens", json=reserve, headers=patient).status_code == 409
    booked = client.post(
        "/api/v1/appointments/tokens", json={**reserve, "schedule_id": data["morning_id"]}, headers=patient,
    )
    assert booked.status_code == 201, booked.text
    assert booked.json()["turno"] == "MA\u00d1ANA"
    assert booked.json()["token_number"] > 0


def test_no_destination_rolls_back_closure_and_keeps_all_tokens(dated_api):
    client, connection, data = dated_api
    connection.execute(text("UPDATE pg_temp.horario_atencion SET is_active = false WHERE day_of_week <> 'MONDAY'"))
    result = client.post(
        f"/api/v1/doctors/schedules/{data['source_id']}/reschedule",
        json={"target_date": str(data["day"])}, headers=headers(data["doctor_id"]),
    )
    assert result.status_code == 409
    assert connection.execute(text("SELECT count(*) FROM pg_temp.schedule_date_override")).scalar_one() == 0
    assert connection.execute(text("SELECT count(*) FROM pg_temp.ficha_medica WHERE reagendado")).scalar_one() == 0


def test_schedule_post_edits_by_id_and_preserves_old_week_until_effective_date(dated_api):
    client, connection, data = dated_api
    # A legacy afternoon ficha has no ID. Its sequence belongs to the afternoon, not the morning.
    connection.execute(text("UPDATE pg_temp.ficha_medica SET schedule_id = NULL WHERE id = :id"),
                       {"id": data["tokens"][2]})
    doctor = headers(data["doctor_id"])
    prefix = "/api/v1/doctors/schedules"
    payload = {"doctor_id": str(data["doctor_id"]), "service_id": data["service_id"]}
    thursday = {
        "day_of_week": "THURSDAY", "start_time": "08:00:00", "end_time": "12:00:00",
        "max_tokens": 8, "turno": "MAÑANA",
    }
    response = client.post(prefix, json={**payload, "schedules": [thursday]}, headers=doctor)
    assert response.status_code == 201, response.text
    response = client.post(
        prefix, json={**payload, "schedules": [{**thursday, "turno": "TARDE"}]}, headers=doctor,
    )
    assert response.status_code == 422
    monday_edit = {
        "id": data["morning_id"], "day_of_week": "MONDAY", "start_time": "09:15:00",
        "end_time": "10:00:00", "max_tokens": 2, "turno": "MAÑANA",
    }
    response = client.post(prefix, json={**payload, "schedules": [monday_edit]}, headers=doctor)
    assert response.status_code == 201, response.text
    following = data["day"] + timedelta(days=7)
    next_version = {**monday_edit, "start_time": "09:30:00", "effective_from": str(following)}
    response = client.post(prefix, json={**payload, "schedules": [next_version]}, headers=doctor)
    assert response.status_code == 201, response.text

    path = f"{prefix}/{data['doctor_id']}/availability"
    query = {"service_id": data["service_id"], "turno": "MAÑANA"}
    current = client.get(path, params={**query, "target_date": str(data["day"])}, headers=doctor).json()
    future = client.get(path, params={**query, "target_date": str(following)}, headers=doctor).json()
    assert [(b["schedule_id"], b["start_time"]) for b in current["blocks"]] == [(data["morning_id"], "09:15:00")]
    assert len(future["blocks"]) == 1
    assert future["blocks"][0]["schedule_id"] != data["morning_id"]
    assert future["blocks"][0]["start_time"] == "09:30:00"


def test_patient_catalog_hides_closed_blocks(dated_api):
    client, _, data = dated_api
    prefix = "/api/v1/doctors/schedules"
    query = {"service_id": data["service_id"], "target_date": str(data["day"]), "turno": "MAÑANA"}
    patient = headers(data["patient_id"])
    catalog = f"{prefix}/availability/by-service"
    available = client.get(catalog, params=query, headers=patient)
    assert available.status_code == 200, available.text
    assert [item["doctor_id"] for item in available.json()] == [str(data["doctor_id"])]
    closed = client.post(
        f"{prefix}/{data['morning_id']}/reschedule",
        json={"target_date": str(data["day"])}, headers=headers(data["doctor_id"]),
    )
    assert closed.status_code == 200, closed.text
    assert client.get(catalog, params=query, headers=patient).json() == []
    direct = client.get(f"{prefix}/{data['doctor_id']}/availability", params=query, headers=patient)
    assert direct.json()["blocks"] == []


def test_call_uses_local_booking_date_and_exact_block_hours(dated_api, monkeypatch):
    from src.features.services.data import dated_schedules

    client, _, data = dated_api
    doctor = headers(data["doctor_id"])
    path = f"/api/v1/appointments/tokens/{data['tokens'][0]}/call"

    class Clock(datetime):
        local_now = datetime.combine(data["day"] - timedelta(days=1), time(15), HOSPITAL_TZ)

        @classmethod
        def now(cls, tz=None):
            return cls.local_now.astimezone(tz)

    monkeypatch.setattr(dated_schedules, "datetime", Clock)
    assert client.post(path, headers=doctor).status_code == 409
    Clock.local_now = datetime.combine(data["day"], time(11), HOSPITAL_TZ)
    assert client.post(path, headers=doctor).status_code == 409
    Clock.local_now = datetime.combine(data["day"], time(17), HOSPITAL_TZ)
    assert client.post(path, headers=doctor).status_code == 409
    Clock.local_now = datetime.combine(data["day"], time(14), HOSPITAL_TZ)
    result = client.post(path, headers=doctor)
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "ATENDIENDO"


def test_today_afternoon_through_attendance_and_reschedule_isolated_by_doctor(dated_api, monkeypatch):
    from src.features.services.data import dated_schedules

    client, connection, data = dated_api
    prefix = "/api/v1/doctors/schedules"
    appointments = "/api/v1/appointments"
    day = datetime.now(HOSPITAL_TZ).date()
    tomorrow = day + timedelta(days=1)
    doctor = headers(data["doctor_id"])
    patient = headers(data["patient_id"])
    second_patient = headers(data["second_patient_id"])
    context = {"service_id": data["service_id"], "doctor_id": str(data["doctor_id"])}
    block = {
        "day_of_week": day.strftime("%A").upper(), "start_time": "18:00:00",
        "end_time": "19:00:00", "max_tokens": 3, "turno": "TARDE", "effective_from": str(day),
    }

    # Other doctor, same specialty, day and hours. Seed active reservations and a dated adjustment.
    other_context = {**context, "doctor_id": str(data["alternate_id"])}
    other_headers = headers(data["alternate_id"])
    assert client.post(prefix, json={**other_context, "schedules": [block]}, headers=other_headers).status_code == 201
    other_blocks = client.get(f"{prefix}/{data['alternate_id']}", headers=other_headers).json()["schedules"]
    other_block = next(item for item in other_blocks if item["start_time"] == "18:00:00")
    connection.execute(text("""
        INSERT INTO pg_temp.ficha_medica
        (id,paciente_id,doctor_id,service_id,target_date,token_number,estimated_time,estado,
         alerta_enviada,created_at,updated_at,schedule_id,turno,reagendado)
        VALUES (:id,:patient,:doctor,:service,:day,99,:now,'EN_ESPERA',
                false,:now,:now,:block,'TARDE',false)
    """), {
        "id": uuid4(), "patient": data["moved_patient_id"], "doctor": data["alternate_id"],
        "service": data["service_id"], "day": day, "now": datetime.now(timezone.utc),
        "block": other_block["id"],
    })
    connection.execute(text("""
        INSERT INTO pg_temp.schedule_date_override (schedule_id,target_date,is_blocked,extra_capacity)
        VALUES (:block,:day,false,1)
    """), {"block": other_block["id"], "day": day})

    tomorrow_block = {**block, "day_of_week": tomorrow.strftime("%A").upper(), "effective_from": str(tomorrow)}
    created = client.post(prefix, json={**context, "schedules": [block, tomorrow_block]}, headers=doctor)
    assert created.status_code == 201, created.text
    blocks = client.get(f"{prefix}/{data['doctor_id']}", headers=doctor).json()["schedules"]
    selected = next(item for item in blocks if item["start_time"] == "18:00:00" and item["effective_from"] == str(day))
    assert (selected["turno"], selected["max_tokens"]) == ("TARDE", 3)
    edit = {**block, "id": selected["id"], "max_tokens": 2}
    edit.pop("effective_from")
    assert client.post(prefix, json={**context, "schedules": [edit]}, headers=doctor).status_code == 201

    catalog = f"{prefix}/availability/by-service"
    query = {"service_id": data["service_id"], "target_date": str(day), "turno": "TARDE"}
    response = client.get(catalog, params=query, headers=patient)
    own = next(item for item in response.json() if item["doctor_id"] == str(data["doctor_id"]))
    assert own["available"] and any(b["schedule_id"] == selected["id"] and b["free_tokens"] == 2 for b in own["blocks"])
    booking = {**context, **query, "schedule_id": selected["id"]}
    reserved = client.post(f"{appointments}/tokens", json=booking, headers=patient)
    assert reserved.status_code == 201, reserved.text
    token_id = reserved.json()["id"]
    [mine] = client.get(f"{appointments}/mi-fichas", headers=patient).json()
    assert mine["id"] == token_id and mine["estado"] == "EN_ESPERA"
    denied = client.post(prefix, json={**context, "schedules": [{**edit, "max_tokens": 1}]}, headers=doctor)
    assert denied.status_code == 400
    assert denied.json()["detail"] == {
        "message": "No es posible modificar el bloque porque tiene fichas reservadas activas",
        "doctor_id": str(data["doctor_id"]), "schedule_id": selected["id"],
        "target_date": str(day), "reason": "active_reservations",
    }

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.combine(day, time(18, 15), HOSPITAL_TZ).astimezone(tz)

    monkeypatch.setattr(dated_schedules, "datetime", Clock)
    called = client.post(f"{appointments}/tokens/{token_id}/call", headers=doctor)
    assert called.status_code == 200 and called.json()["status"] == "ATENDIENDO"
    completed = client.post(f"{appointments}/tokens/{token_id}/complete", headers=doctor)
    assert completed.status_code == 200 and completed.json()["status"] == "ATENDIDO"
    assert client.get(f"{appointments}/mi-fichas", headers=patient).json()[0]["estado"] == "ATENDIDO"

    next_one = client.post(f"{appointments}/tokens", json=booking, headers=second_patient)
    assert next_one.status_code == 201, next_one.text
    closed = client.post(f"{prefix}/{selected['id']}/reschedule", json={"target_date": str(day)}, headers=doctor)
    assert closed.status_code == 200, closed.text
    [moved] = closed.json()["tokens"]
    assert moved["token_id"] == next_one.json()["id"] and moved["reagendado"]
    assert moved["doctor_id"] == str(data["doctor_id"]) and moved["target_date"] == str(tomorrow)
    blocked_edit = client.post(
        prefix, json={**context, "schedules": [{**edit, "max_tokens": 1}]}, headers=doctor,
    )
    assert blocked_edit.status_code == 400
    assert blocked_edit.json()["detail"]["reason"] == "date_override"
    assert blocked_edit.json()["detail"]["schedule_id"] == selected["id"]
    shown = client.get(catalog, params=query, headers=second_patient).json()
    assert all(b["schedule_id"] != selected["id"] for item in shown for b in item["blocks"])
    assert any(b["schedule_id"] == other_block["id"] for item in shown for b in item["blocks"])
    patient_ficha = client.get(f"{appointments}/mi-fichas", headers=second_patient).json()[0]
    assert patient_ficha["id"] == moved["token_id"] and patient_ficha["reagendado"]
    assert patient_ficha["target_date"] == str(tomorrow)
    assert connection.execute(text("SELECT count(*) FROM pg_temp.sancion_paciente")).scalar_one() == 0

"""API integration tests for Appeal Submission & Evidence Upload (CU-09 / B-008)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from src.features.appointments.application.ports import IAppointmentUnitOfWork
from src.features.appointments.data.media_storage import MAX_APPEAL_FILE_BYTES, LocalStorageService
from src.features.appointments.domain.models import (
    EstadoImpugnacion,
    ImpugnacionSancion,
    SancionPaciente,
)
from src.features.appointments.domain.ports import (
    IAppealRepository,
    ISanctionRepository,
)
from src.features.appointments.presentation.routes import (
    get_appeal_repository,
    get_appointment_uow,
    get_media_storage_service,
    get_sanction_repository,
)
from src.features.users.data.auth.jwt_service import PyJWTTokenService
from src.features.users.domain.models import User
from src.features.users.domain.ports import IUserRepository
from src.features.users.presentation.routes import get_user_repository
from src.main import app


class _UserRepo(IUserRepository):
    def __init__(self) -> None:
        self.users: Dict[uuid.UUID, User] = {}

    def save(self, user: User) -> None:
        self.users[user.id] = user

    def find_by_id(self, user_id: uuid.UUID) -> Optional[User]:
        return self.users.get(user_id)

    def find_by_email(self, email: str) -> Optional[User]:
        return None

    def delete(self, user_id: uuid.UUID) -> None:
        self.users.pop(user_id, None)


class _SanctionRepo(ISanctionRepository):
    def __init__(self) -> None:
        self.sanctions: Dict[uuid.UUID, SancionPaciente] = {}

    def find_active_for_patient(self, paciente_id: uuid.UUID, current_time=None) -> Optional[SancionPaciente]:
        return next((s for s in self.sanctions.values() if s.paciente_id == paciente_id and s.esta_activa(current_time)), None)

    def find_by_id(self, sanction_id: uuid.UUID) -> Optional[SancionPaciente]:
        return self.sanctions.get(sanction_id)

    def find_by_appointment_id(self, appointment_id: uuid.UUID) -> Optional[SancionPaciente]:
        return None

    def save(self, sanction: SancionPaciente) -> None:
        self.sanctions[sanction.id] = sanction


class _AppealRepo(IAppealRepository):
    def __init__(self) -> None:
        self.appeals: Dict[uuid.UUID, ImpugnacionSancion] = {}

    def save(self, appeal: ImpugnacionSancion) -> None:
        self.appeals[appeal.id] = appeal

    def find_by_id(self, appeal_id: uuid.UUID) -> Optional[ImpugnacionSancion]:
        return self.appeals.get(appeal_id)

    def find_pending_by_sanction(self, sancion_id: uuid.UUID) -> Optional[ImpugnacionSancion]:
        return next((a for a in self.appeals.values() if a.sancion_id == sancion_id and a.estado == EstadoImpugnacion.PENDIENTE_DE_REVISION), None)

    def list_pending(self) -> List[ImpugnacionSancion]:
        return [a for a in self.appeals.values() if a.estado == EstadoImpugnacion.PENDIENTE_DE_REVISION]


class _UoW(IAppointmentUnitOfWork):
    def __enter__(self) -> _UoW:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


@pytest.fixture()
def env(tmp_path: Path):
    user_repo = _UserRepo()
    sanction_repo = _SanctionRepo()
    appeal_repo = _AppealRepo()
    uow = _UoW()
    storage = LocalStorageService(base_dir=tmp_path)

    app.dependency_overrides[get_user_repository] = lambda: user_repo
    app.dependency_overrides[get_sanction_repository] = lambda: sanction_repo
    app.dependency_overrides[get_appeal_repository] = lambda: appeal_repo
    app.dependency_overrides[get_appointment_uow] = lambda: uow
    app.dependency_overrides[get_media_storage_service] = lambda: storage

    yield {
        "client": TestClient(app),
        "jwt": PyJWTTokenService(),
        "user_repo": user_repo,
        "sanction_repo": sanction_repo,
        "appeal_repo": appeal_repo,
        "storage_dir": tmp_path,
    }
    app.dependency_overrides.clear()


def _seed_patient(repo: _UserRepo, jwt: PyJWTTokenService, email: str) -> tuple[User, dict]:
    user = User(id=uuid.uuid4(), email=email, password_hash="x", role="patient", is_active=True)
    repo.save(user)
    tok = jwt.create_access_token({"sub": str(user.id), "email": email, "role": "patient"})
    return user, {"Authorization": f"Bearer {tok}"}


def test_bdd1_and_bdd4_submit_appeal_and_prevent_duplicate(env):
    patient, headers = _seed_patient(env["user_repo"], env["jwt"], "p@test.com")
    now = datetime.now(timezone.utc)
    sanction = SancionPaciente(
        paciente_id=patient.id,
        appointment_id=uuid.uuid4(),
        start_time=now - timedelta(hours=1),
        expires_at=now + timedelta(hours=47),
    )
    env["sanction_repo"].save(sanction)

    resp = env["client"].post(
        f"/api/v1/appointments/sanctions/{sanction.id}/appeals",
        data={"motivo": "Medical emergency certificate"},
        files={"file": ("doctor_note.jpg", b"fake-jpeg-data", "image/jpeg")},
        headers=headers,
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "PENDIENTE_DE_REVISION"
    assert body["evidence_url"].startswith("/media/appeals/")
    assert len(list(env["storage_dir"].iterdir())) == 1
    assert env["sanction_repo"].find_by_id(sanction.id).esta_activa() is True

    # Duplicate pending appeal -> 409
    dup_resp = env["client"].post(
        f"/api/v1/appointments/sanctions/{sanction.id}/appeals",
        data={"motivo": "Trying again with another certificate"},
        files={"file": ("note2.jpg", b"fake-jpeg-data", "image/jpeg")},
        headers=headers,
    )
    assert dup_resp.status_code == 409


def test_bdd2_and_bdd3_missing_file_and_missing_sanction_return_400(env):
    patient, headers = _seed_patient(env["user_repo"], env["jwt"], "p@test.com")
    other, other_headers = _seed_patient(env["user_repo"], env["jwt"], "other@test.com")
    now = datetime.now(timezone.utc)
    sanction = SancionPaciente(
        paciente_id=patient.id,
        appointment_id=uuid.uuid4(),
        start_time=now - timedelta(hours=1),
        expires_at=now + timedelta(hours=47),
    )
    env["sanction_repo"].save(sanction)

    # Without file -> 400 RN-08 message
    no_file_resp = env["client"].post(
        f"/api/v1/appointments/sanctions/{sanction.id}/appeals",
        data={"motivo": "I was sick"},
        headers=headers,
    )
    assert no_file_resp.status_code == 400
    assert "Es obligatorio adjuntar un archivo de comprobante" in no_file_resp.json()["detail"]

    # Non-existent sanction -> 400
    missing_resp = env["client"].post(
        f"/api/v1/appointments/sanctions/{uuid.uuid4()}/appeals",
        data={"motivo": "Medical emergency certificate"},
        files={"file": ("note.jpg", b"jpeg", "image/jpeg")},
        headers=headers,
    )
    assert missing_resp.status_code == 400

    # Foreign sanction -> 403
    foreign_resp = env["client"].post(
        f"/api/v1/appointments/sanctions/{sanction.id}/appeals",
        data={"motivo": "Medical emergency certificate"},
        files={"file": ("note.jpg", b"jpeg", "image/jpeg")},
        headers=other_headers,
    )
    assert foreign_resp.status_code == 403


@pytest.mark.parametrize(
    "filename, mime, suffix",
    [
        ("certificado.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"),
        ("archivo-sin-extension", "application/octet-stream", ".bin"),
        ("comprobante.html", "text/html", ".html"),
    ],
)
def test_appeal_accepts_generic_attachment_and_serves_it_as_download(env, monkeypatch, filename, mime, suffix):
    patient, headers = _seed_patient(env["user_repo"], env["jwt"], "p@test.com")
    now = datetime.now(timezone.utc)
    sanction = SancionPaciente(
        paciente_id=patient.id, start_time=now - timedelta(hours=1), expires_at=now + timedelta(hours=47),
    )
    env["sanction_repo"].save(sanction)
    content = b"opaque evidence bytes"
    submitted = env["client"].post(
        f"/api/v1/appointments/sanctions/{sanction.id}/appeals",
        data={"motivo": "Presento un comprobante"},
        files={"file": (filename, content, mime)},
        headers=headers,
    )
    assert submitted.status_code == 201
    url = submitted.json()["evidence_url"]
    assert url.endswith(suffix)
    assert len(url) <= 512
    assert env["appeal_repo"].find_pending_by_sanction(sanction.id).evidencia_url == url

    mount = next(route for route in app.routes if getattr(route, "name", None) == "appeal-media")
    monkeypatch.setattr(mount.app, "all_directories", [env["storage_dir"]])
    response = env["client"].get(url, headers={"Origin": "http://localhost:3000"})
    assert response.status_code == 200
    assert response.content == content
    assert response.headers["Content-Disposition"] == "attachment"
    assert response.headers["Content-Type"] == "application/octet-stream"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_appeal_rejects_oversize_attachment_before_persisting(env):
    patient, headers = _seed_patient(env["user_repo"], env["jwt"], "p@test.com")
    now = datetime.now(timezone.utc)
    sanction = SancionPaciente(
        paciente_id=patient.id, start_time=now - timedelta(hours=1), expires_at=now + timedelta(hours=47),
    )
    env["sanction_repo"].save(sanction)
    response = env["client"].post(
        f"/api/v1/appointments/sanctions/{sanction.id}/appeals",
        data={"motivo": "Presento un comprobante"},
        files={"file": ("grande.zip", b"x" * (MAX_APPEAL_FILE_BYTES + 1), "application/zip")},
        headers=headers,
    )
    assert response.status_code == 413
    assert "10 MiB" in response.json()["detail"]
    assert not list(env["storage_dir"].iterdir())
    assert env["appeal_repo"].find_pending_by_sanction(sanction.id) is None

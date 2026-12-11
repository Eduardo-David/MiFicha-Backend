"""Media storage adapters for documentary appeal evidence (CU-09 / B-008)."""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Optional

import httpx

from src.core.config import Settings, settings
from src.features.appointments.domain.exceptions import (
    FaltaEvidenciaDocumentalError,
    EvidenciaDemasiadoGrandeError,
)
from src.features.appointments.domain.ports import IMediaStorageService

MAX_APPEAL_FILE_BYTES = 10 * 1024 * 1024
_SAFE_SUFFIX = re.compile(r"\.[a-z0-9][a-z0-9_-]{0,23}")


def _validate_and_name_file(file_content: bytes, filename: str) -> str:
    """Accept opaque file bytes and keep only a safe suffix on the generated name."""
    if not file_content:
        raise FaltaEvidenciaDocumentalError()
    if len(file_content) > MAX_APPEAL_FILE_BYTES:
        raise EvidenciaDemasiadoGrandeError()

    suffix = Path(filename.replace("\\", "/")).suffix.lower()
    extension = suffix if _SAFE_SUFFIX.fullmatch(suffix) else ".bin"
    return f"{uuid.uuid4().hex}{extension}"


class LocalStorageService(IMediaStorageService):
    """Persist documentary appeal evidence under local MEDIA_ROOT/appeals/."""

    def __init__(self, base_dir: Optional[Path | str] = None) -> None:
        self.base_dir = (
            Path(base_dir)
            if base_dir is not None
            else Path(settings.MEDIA_ROOT) / "appeals"
        )

    def save_file(
        self,
        file_content: bytes,
        filename: str,
        content_type: str,
    ) -> str:
        stored_name = _validate_and_name_file(file_content, filename)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        target_path = self.base_dir / stored_name
        target_path.write_bytes(file_content)
        return f"/media/appeals/{stored_name}"


class SupabaseStorageService(IMediaStorageService):
    """Persist documentary appeal evidence to a Supabase Storage bucket."""

    def __init__(
        self,
        supabase_url: str,
        service_key: str,
        bucket: str = "appeals",
    ) -> None:
        self.supabase_url = supabase_url.rstrip("/")
        self.service_key = service_key
        self.bucket = bucket

    def save_file(
        self,
        file_content: bytes,
        filename: str,
        content_type: str,
    ) -> str:
        stored_name = _validate_and_name_file(file_content, filename)
        upload_url = (
            f"{self.supabase_url}/storage/v1/object/{self.bucket}/{stored_name}"
        )
        headers = {
            "Authorization": f"Bearer {self.service_key}",
            "apikey": self.service_key,
            "Content-Type": "application/octet-stream",
        }
        response = httpx.post(
            upload_url,
            content=file_content,
            headers=headers,
            timeout=15.0,
        )
        response.raise_for_status()
        return (
            f"{self.supabase_url}/storage/v1/object/public/"
            f"{self.bucket}/{stored_name}"
        )


class CloudinaryStorageService(IMediaStorageService):
    """Persist documentary appeal evidence via Cloudinary unsigned upload API."""

    def __init__(self, cloud_name: str, upload_preset: str) -> None:
        self.cloud_name = cloud_name
        self.upload_preset = upload_preset

    def save_file(
        self,
        file_content: bytes,
        filename: str,
        content_type: str,
    ) -> str:
        stored_name = _validate_and_name_file(file_content, filename)
        upload_url = (
            f"https://api.cloudinary.com/v1_1/{self.cloud_name}/auto/upload"
        )
        response = httpx.post(
            upload_url,
            data={"upload_preset": self.upload_preset},
            files={"file": (stored_name, file_content, "application/octet-stream")},
            timeout=15.0,
        )
        response.raise_for_status()
        payload = response.json()
        return str(payload["secure_url"])


def build_media_storage_service(
    app_settings: Settings = settings,
) -> IMediaStorageService:
    """Select media storage adapter based on STORAGE_BACKEND environment variable."""
    backend = app_settings.STORAGE_BACKEND.strip().lower()
    if backend == "supabase":
        if not app_settings.SUPABASE_URL or not app_settings.SUPABASE_SERVICE_KEY:
            raise ValueError(
                "SUPABASE_URL and SUPABASE_SERVICE_KEY are required when STORAGE_BACKEND=supabase"
            )
        return SupabaseStorageService(
            supabase_url=app_settings.SUPABASE_URL,
            service_key=app_settings.SUPABASE_SERVICE_KEY,
            bucket=app_settings.SUPABASE_BUCKET,
        )
    if backend == "cloudinary":
        if (
            not app_settings.CLOUDINARY_CLOUD_NAME
            or not app_settings.CLOUDINARY_UPLOAD_PRESET
        ):
            raise ValueError(
                "CLOUDINARY_CLOUD_NAME and CLOUDINARY_UPLOAD_PRESET are required when STORAGE_BACKEND=cloudinary"
            )
        return CloudinaryStorageService(
            cloud_name=app_settings.CLOUDINARY_CLOUD_NAME,
            upload_preset=app_settings.CLOUDINARY_UPLOAD_PRESET,
        )
    if backend == "local":
        return LocalStorageService(base_dir=Path(app_settings.MEDIA_ROOT) / "appeals")
    raise ValueError(
        f"Unsupported STORAGE_BACKEND '{app_settings.STORAGE_BACKEND}'. Use local, supabase, or cloudinary."
    )

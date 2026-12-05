"""Media storage adapters for documentary appeal evidence (CU-09 / B-008)."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from src.features.appointments.domain.exceptions import (
    FaltaEvidenciaDocumentalError,
    FormatoEvidenciaInvalidoError,
)
from src.features.appointments.domain.ports import IMediaStorageService

ALLOWED_CONTENT_TYPES = frozenset(
    {
        "image/jpeg",
        "image/jpg",
        "image/png",
        "image/webp",
        "application/pdf",
    }
)
ALLOWED_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".pdf"})


class LocalStorageService(IMediaStorageService):
    """Persist documentary appeal evidence under local /media/appeals/ directory."""

    def __init__(self, base_dir: Path | str = "media/appeals") -> None:
        self.base_dir = Path(base_dir)

    def save_file(
        self,
        file_content: bytes,
        filename: str,
        content_type: str,
    ) -> str:
        """Validate evidence type/non-empty bytes and write safely to local storage."""
        if not file_content:
            raise FaltaEvidenciaDocumentalError()

        ext = os.path.splitext(filename or "")[1].lower()
        normalized_type = (content_type or "").split(";")[0].strip().lower()
        if (
            normalized_type not in ALLOWED_CONTENT_TYPES
            and ext not in ALLOWED_EXTENSIONS
        ):
            raise FormatoEvidenciaInvalidoError()

        safe_ext = ext if ext in ALLOWED_EXTENSIONS else ".bin"
        stored_name = f"{uuid.uuid4().hex}{safe_ext}"
        self.base_dir.mkdir(parents=True, exist_ok=True)
        target_path = self.base_dir / stored_name
        target_path.write_bytes(file_content)
        return f"/media/appeals/{stored_name}"

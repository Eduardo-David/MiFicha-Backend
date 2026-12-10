#scr/core/config.py
"""Application configuration supporting both Docker/VPS and PaaS environments."""

from __future__ import annotations

from typing import List, Optional

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


from pathlib import Path
from typing import List, Optional

from dotenv import load_dotenv
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(_ENV_FILE, override=False)

class Settings(BaseSettings):
    """Environment-driven settings for MiFicha Backend."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    PROJECT_NAME: str = "MiFicha Backend"
    API_V1_STR: str = "/api/v1"

    # Database: accept either full DATABASE_URL (Render/Neon/Supabase) or split POSTGRES_* (Docker/VPS)
    DATABASE_URL_OVERRIDE: Optional[str] = Field(default=None, alias="DATABASE_URL")
    POSTGRES_SERVER: Optional[str] = None
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: Optional[str] = None
    POSTGRES_PASSWORD: Optional[str] = None
    POSTGRES_DB: Optional[str] = None
    POSTGRES_SSLMODE: Optional[str] = None

    # Cryptographic & Security Settings
    JWT_SECRET_KEY: str = Field(...)
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    JWT_ALGORITHM: str = "HS256"

    # Runtime & CORS
    CORS_ORIGINS: str = "*"
    RUN_MIGRATIONS: bool = True

    # Media Storage (local persistent disk for VPS, or Supabase/Cloudinary for ephemeral PaaS)
    MEDIA_ROOT: str = "media"
    STORAGE_BACKEND: str = "local"
    SUPABASE_URL: Optional[str] = None
    SUPABASE_SERVICE_KEY: Optional[str] = None
    SUPABASE_BUCKET: str = "appeals"
    CLOUDINARY_CLOUD_NAME: Optional[str] = None
    CLOUDINARY_UPLOAD_PRESET: Optional[str] = None

    @model_validator(mode="after")
    def _validate_database_settings(self) -> Settings:
        if self.DATABASE_URL_OVERRIDE and self.DATABASE_URL_OVERRIDE.strip():
            return self
        missing = [
            name
            for name, val in (
                ("POSTGRES_SERVER", self.POSTGRES_SERVER),
                ("POSTGRES_USER", self.POSTGRES_USER),
                ("POSTGRES_PASSWORD", self.POSTGRES_PASSWORD),
                ("POSTGRES_DB", self.POSTGRES_DB),
            )
            if not val
        ]
        if missing:
            raise ValueError(
                "Provide either DATABASE_URL or all POSTGRES_* variables: "
                + ", ".join(missing)
            )
        return self

    @property
    def DATABASE_URL(self) -> str:
        """Return SQLAlchemy-compatible PostgreSQL connection URL."""
        if self.DATABASE_URL_OVERRIDE and self.DATABASE_URL_OVERRIDE.strip():
            raw = self.DATABASE_URL_OVERRIDE.strip()
            if raw.startswith("postgres://"):
                return "postgresql+psycopg2://" + raw[len("postgres://") :]
            if raw.startswith("postgresql://"):
                return "postgresql+psycopg2://" + raw[len("postgresql://") :]
            return raw

        server = self.POSTGRES_SERVER or "localhost"
        host_part = server if ":" in server else f"{server}:{self.POSTGRES_PORT}"
        url = (
            f"postgresql+psycopg2://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{host_part}/{self.POSTGRES_DB}"
        )
        if self.POSTGRES_SSLMODE:
            url += f"?sslmode={self.POSTGRES_SSLMODE}"
        return url

    @property
    def cors_origins_list(self) -> List[str]:
        """Parse comma-separated CORS_ORIGINS into a list."""
        raw = self.CORS_ORIGINS.strip()
        if not raw or raw == "*":
            return ["*"]
        return [origin.strip() for origin in raw.split(",") if origin.strip()]


settings = Settings()
"""Unit tests for portable deployment configuration & media storage factory."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.core.config import Settings
from src.features.appointments.data.media_storage import (
    CloudinaryStorageService,
    LocalStorageService,
    SupabaseStorageService,
    build_media_storage_service,
)


def test_settings_normalizes_cloud_database_url_variants():
    s1 = Settings(
        _env_file=None,
        DATABASE_URL="postgres://u:p@host.neon.tech:5432/db?sslmode=require",
        JWT_SECRET_KEY="secret",
    )
    assert (
        s1.DATABASE_URL
        == "postgresql+psycopg2://u:p@host.neon.tech:5432/db?sslmode=require"
    )

    s2 = Settings(
        _env_file=None,
        DATABASE_URL="postgresql://u:p@host.supabase.co:6543/postgres",
        JWT_SECRET_KEY="secret",
    )
    assert (
        s2.DATABASE_URL
        == "postgresql+psycopg2://u:p@host.supabase.co:6543/postgres"
    )


def test_settings_builds_split_postgres_url_and_requires_db_config(monkeypatch):
    for var in (
        "DATABASE_URL",
        "POSTGRES_SERVER",
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
    ):
        monkeypatch.delenv(var, raising=False)

    s = Settings(
        _env_file=None,
        POSTGRES_SERVER="db.internal",
        POSTGRES_PORT=5433,
        POSTGRES_USER="mificha",
        POSTGRES_PASSWORD="pw",
        POSTGRES_DB="prod_db",
        POSTGRES_SSLMODE="require",
        JWT_SECRET_KEY="secret",
        CORS_ORIGINS="https://app.mificha.com, https://admin.mificha.com",
    )
    assert (
        s.DATABASE_URL
        == "postgresql+psycopg2://mificha:pw@db.internal:5433/prod_db?sslmode=require"
    )
    assert s.cors_origins_list == [
        "https://app.mificha.com",
        "https://admin.mificha.com",
    ]

    with pytest.raises(ValidationError):
        Settings(_env_file=None, JWT_SECRET_KEY="secret")


def test_build_media_storage_service_backends(tmp_path):
    local_cfg = Settings(
        _env_file=None,
        DATABASE_URL="postgresql://u:p@localhost:5432/db",
        JWT_SECRET_KEY="secret",
        STORAGE_BACKEND="local",
        MEDIA_ROOT=str(tmp_path),
    )
    assert isinstance(build_media_storage_service(local_cfg), LocalStorageService)

    supa_cfg = Settings(
        _env_file=None,
        DATABASE_URL="postgresql://u:p@localhost:5432/db",
        JWT_SECRET_KEY="secret",
        STORAGE_BACKEND="supabase",
        SUPABASE_URL="https://xyz.supabase.co",
        SUPABASE_SERVICE_KEY="srv-key",
    )
    assert isinstance(build_media_storage_service(supa_cfg), SupabaseStorageService)

    cloud_cfg = Settings(
        _env_file=None,
        DATABASE_URL="postgresql://u:p@localhost:5432/db",
        JWT_SECRET_KEY="secret",
        STORAGE_BACKEND="cloudinary",
        CLOUDINARY_CLOUD_NAME="demo",
        CLOUDINARY_UPLOAD_PRESET="unsigned",
    )
    assert isinstance(build_media_storage_service(cloud_cfg), CloudinaryStorageService)

    bad_cfg = Settings(
        _env_file=None,
        DATABASE_URL="postgresql://u:p@localhost:5432/db",
        JWT_SECRET_KEY="secret",
        STORAGE_BACKEND="supabase",
    )
    with pytest.raises(ValueError):
        build_media_storage_service(bad_cfg)

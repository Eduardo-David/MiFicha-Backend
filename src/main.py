from pathlib import Path

import sqlalchemy as sa
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlmodel import Session
from starlette.responses import Response
from starlette.types import Scope

from src.core.config import settings
from src.core.database import get_session
from src.features.appointments.presentation.admin_appeals_routes import (
    admin_appeals_router,
)
from src.features.appointments.presentation.routes import appointments_router
from src.features.reports.presentation.routes import admin_reports_router
from src.features.services.presentation.routes import services_router
from src.features.services.presentation.schedules_routes import doctors_router, schedules_router
from src.features.users.presentation.admin_routes import admin_users_router
from src.features.users.presentation.routes import auth_router, users_router
from src.features.users.presentation.staff_profile_routes import staff_profile_router

app = FastAPI(title=settings.PROJECT_NAME)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)


@app.get("/api/v1/health")
def health_check():
    return {"status": "ok", "project": settings.PROJECT_NAME}


@app.get("/api/v1/health/db")
def database_health_check(session: Session = Depends(get_session)):
    """Verify PostgreSQL connectivity for PaaS and container readiness checks."""
    try:
        session.exec(sa.text("SELECT 1")).first()
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc


class AppealEvidenceFiles(StaticFiles):
    """Serve user-supplied evidence as downloads."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code in (200, 206):
            response.headers["Content-Disposition"] = "attachment"
            response.headers["Content-Type"] = "application/octet-stream"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response


if settings.STORAGE_BACKEND.strip().lower() == "local":
    appeal_media_root = Path(settings.MEDIA_ROOT) / "appeals"
    appeal_media_root.mkdir(parents=True, exist_ok=True)
    app.mount("/media/appeals", AppealEvidenceFiles(directory=appeal_media_root), name="appeal-media")


app.include_router(staff_profile_router, prefix=settings.API_V1_STR, tags=["staff-profile"])
app.include_router(auth_router, prefix=f"{settings.API_V1_STR}/auth", tags=["auth"])
app.include_router(
    users_router, prefix=f"{settings.API_V1_STR}/usuarios", tags=["usuarios"]
)
app.include_router(
    admin_users_router,
    prefix=f"{settings.API_V1_STR}/admin/users",
    tags=["admin-users"],
)
app.include_router(
    services_router, prefix=f"{settings.API_V1_STR}/services", tags=["services"]
)
app.include_router(doctors_router, prefix=f"{settings.API_V1_STR}/doctors", tags=["doctors"])
app.include_router(
    schedules_router,
    prefix=f"{settings.API_V1_STR}/doctors/schedules",
    tags=["doctor-schedules"],
)
app.include_router(
    appointments_router,
    prefix=f"{settings.API_V1_STR}/appointments",
    tags=["appointments"],
)
app.include_router(
    admin_appeals_router,
    prefix=f"{settings.API_V1_STR}/admin/appeals",
    tags=["admin-appeals"],
)
app.include_router(
    admin_reports_router,
    prefix=f"{settings.API_V1_STR}/admin/reports",
    tags=["admin-reports"],
)

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from src.core.config import settings
from src.features.users.presentation.routes import auth_router, users_router
from src.features.users.presentation.admin_routes import admin_users_router
from src.features.services.presentation.routes import services_router
from src.features.services.presentation.schedules_routes import schedules_router
from src.features.appointments.presentation.routes import appointments_router
from src.features.appointments.presentation.admin_appeals_routes import admin_appeals_router
from src.features.reports.presentation.routes import admin_reports_router

app = FastAPI(title=settings.PROJECT_NAME)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/api/v1/health")
def health_check():
    return {"status": "ok", "project": settings.PROJECT_NAME}

app.include_router(auth_router, prefix=f"{settings.API_V1_STR}/auth", tags=["auth"])
app.include_router(users_router, prefix=f"{settings.API_V1_STR}/usuarios", tags=["usuarios"])
app.include_router(admin_users_router, prefix=f"{settings.API_V1_STR}/admin/users", tags=["admin-users"])
app.include_router(services_router, prefix=f"{settings.API_V1_STR}/services", tags=["services"])
app.include_router(schedules_router, prefix=f"{settings.API_V1_STR}/doctors/schedules", tags=["doctor-schedules"])
app.include_router(appointments_router, prefix=f"{settings.API_V1_STR}/appointments", tags=["appointments"])
app.include_router(admin_appeals_router, prefix=f"{settings.API_V1_STR}/admin/appeals", tags=["admin-appeals"])
app.include_router(admin_reports_router, prefix=f"{settings.API_V1_STR}/admin/reports", tags=["admin-reports"])


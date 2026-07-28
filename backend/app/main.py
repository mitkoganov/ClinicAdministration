from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.appointments import router as appointments_router
from app.api.auth import router as auth_router
from app.api.availability import router as availability_router
from app.api.calendar_blocks import router as calendar_blocks_router
from app.api.clinic import router as clinic_router
from app.api.health import router as health_router
from app.api.notification_settings import router as notification_settings_router
from app.api.notification_templates import router as notification_templates_router
from app.api.notifications import appointment_notifications_router, patient_notifications_router
from app.api.notifications import router as notifications_router
from app.api.patient_communication_preferences import (
    router as patient_communication_preferences_router,
)
from app.api.patients import router as patients_router
from app.api.provider_schedules import router as provider_schedules_router
from app.api.reminder_rules import router as reminder_rules_router
from app.api.rooms import router as rooms_router
from app.api.service_types import router as service_types_router
from app.api.staff import router as staff_router
from app.api.tenant_context import router as tenant_context_router
from app.api.tenant_scoped_records import router as tenant_scoped_records_router
from app.core.config import get_settings
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.session_cookies import register_invalid_session_cookie_clearing


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings)

    app = FastAPI(
        title="Clinic Admin Platform API",
        version="0.1.0",
        description="Foundation service — no business functionality yet.",
    )

    cors_origins = settings.resolved_cors_origins()
    if cors_origins:
        # Explicit allowlist only, never a wildcard - required alongside
        # `allow_credentials=True` for the session cookie to be sent/
        # read cross-origin at all (see Settings.cors_allowed_origins).
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    register_error_handlers(app)
    register_invalid_session_cookie_clearing(app)
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(tenant_context_router)
    app.include_router(tenant_scoped_records_router)
    app.include_router(clinic_router)
    app.include_router(staff_router)
    app.include_router(rooms_router)
    app.include_router(service_types_router)
    app.include_router(provider_schedules_router)
    app.include_router(calendar_blocks_router)
    app.include_router(availability_router)
    app.include_router(appointments_router)
    app.include_router(patients_router)
    app.include_router(notification_settings_router)
    app.include_router(reminder_rules_router)
    app.include_router(notification_templates_router)
    app.include_router(notifications_router)
    app.include_router(appointment_notifications_router)
    app.include_router(patient_notifications_router)
    app.include_router(patient_communication_preferences_router)

    return app


app = create_app()

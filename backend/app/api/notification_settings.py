from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.csrf import require_csrf
from app.core.tenant_context import TenantContext, get_tenant_context
from app.db.session import get_db
from app.schemas.notifications import (
    TenantNotificationSettingsRead,
    TenantNotificationSettingsUpdate,
)
from app.services.notification_settings_service import NotificationSettingsService

router = APIRouter(prefix="/api/v1/notification-settings", tags=["notifications"])


@router.get("", response_model=TenantNotificationSettingsRead)
def get_notification_settings(
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> TenantNotificationSettingsRead:
    settings = NotificationSettingsService(db).get(context)
    return TenantNotificationSettingsRead.model_validate(settings)


@router.patch(
    "", response_model=TenantNotificationSettingsRead, dependencies=[Depends(require_csrf)]
)
def update_notification_settings(
    payload: TenantNotificationSettingsUpdate,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> TenantNotificationSettingsRead:
    updated = NotificationSettingsService(db).update(
        context, payload.expected_version, values=payload.to_values()
    )
    return TenantNotificationSettingsRead.model_validate(updated)

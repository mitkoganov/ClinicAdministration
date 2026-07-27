import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.authorization import NOTIFICATION_BODY_VISIBLE_ROLES
from app.core.config import Settings, get_settings
from app.core.csrf import require_csrf
from app.core.tenant_context import TenantContext, get_tenant_context
from app.db.session import get_db
from app.models.notification_delivery_attempt import NotificationDeliveryAttempt
from app.models.notification_message import NotificationMessage
from app.schemas.notifications import (
    NotificationDeliveryAttemptRead,
    NotificationMessageDetailRead,
    NotificationMessageList,
    NotificationMessageRestrictedRead,
    NotificationResendRequest,
    NotificationSendReminderRequest,
)
from app.services.notification_history_service import NotificationHistoryService
from app.services.notification_management_service import NotificationManagementService

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])
appointment_notifications_router = APIRouter(
    prefix="/api/v1/appointments/{appointment_id}/notifications", tags=["notifications"]
)
patient_notifications_router = APIRouter(
    prefix="/api/v1/patients/{patient_id}/notifications", tags=["notifications"]
)

_MessageResponse = NotificationMessageRestrictedRead | NotificationMessageDetailRead


def _serialize(
    context: TenantContext,
    message: NotificationMessage,
    attempts: list[NotificationDeliveryAttempt] | None = None,
) -> _MessageResponse:
    """The single chokepoint every notification-message response goes
    through - rendered-body visibility depends ONLY on
    `NOTIFICATION_BODY_VISIBLE_ROLES` (AUDITOR gets masked/redacted
    history, mirroring app.api.appointments._serialize /
    app.api.patients._serialize exactly). No route may call
    `NotificationMessageDetailRead.model_validate(...)` directly."""
    if context.role in NOTIFICATION_BODY_VISIBLE_ROLES:
        detail = NotificationMessageDetailRead.model_validate(message)
        detail.attempts = [
            NotificationDeliveryAttemptRead.model_validate(a) for a in (attempts or [])
        ]
        return detail
    return NotificationMessageRestrictedRead.model_validate(message)


@router.get("/{notification_id}", response_model=_MessageResponse)
def get_notification(
    notification_id: uuid.UUID,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> _MessageResponse:
    message, attempts = NotificationHistoryService(db).get_detail(context, notification_id)
    return _serialize(context, message, attempts)


@router.post(
    "/{notification_id}/retry",
    response_model=_MessageResponse,
    dependencies=[Depends(require_csrf)],
)
def retry_notification(
    notification_id: uuid.UUID,
    payload: NotificationResendRequest,
    context: TenantContext = Depends(get_tenant_context),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> _MessageResponse:
    NotificationManagementService(db, settings).resend_failed_message(
        context, notification_id, reason_category=payload.reason_category
    )
    message, attempts = NotificationHistoryService(db).get_detail(context, notification_id)
    return _serialize(context, message, attempts)


@router.post(
    "/{notification_id}/cancel",
    response_model=_MessageResponse,
    dependencies=[Depends(require_csrf)],
)
def cancel_notification(
    notification_id: uuid.UUID,
    context: TenantContext = Depends(get_tenant_context),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> _MessageResponse:
    NotificationManagementService(db, settings).cancel_queued_message(context, notification_id)
    message, attempts = NotificationHistoryService(db).get_detail(context, notification_id)
    return _serialize(context, message, attempts)


@appointment_notifications_router.get("", response_model=NotificationMessageList)
def list_appointment_notifications(
    appointment_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> NotificationMessageList:
    items, total = NotificationHistoryService(db).list_for_appointment(
        context, appointment_id, limit=limit, offset=offset
    )
    return NotificationMessageList(
        items=[_serialize(context, item) for item in items], total=total, limit=limit, offset=offset
    )


@appointment_notifications_router.post(
    "/send",
    response_model=NotificationMessageDetailRead | NotificationMessageRestrictedRead | None,
    dependencies=[Depends(require_csrf)],
)
def send_confirmation_now(
    appointment_id: uuid.UUID,
    context: TenantContext = Depends(get_tenant_context),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> _MessageResponse | None:
    outbox = NotificationManagementService(db, settings).send_confirmation_now(
        context, appointment_id
    )
    if outbox is None:
        return None
    message, attempts = NotificationHistoryService(db).get_detail_by_outbox_id(context, outbox.id)
    return _serialize(context, message, attempts)


@appointment_notifications_router.post(
    "/reminder",
    response_model=NotificationMessageDetailRead | NotificationMessageRestrictedRead | None,
    dependencies=[Depends(require_csrf)],
)
def send_reminder_now(
    appointment_id: uuid.UUID,
    payload: NotificationSendReminderRequest,
    context: TenantContext = Depends(get_tenant_context),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> _MessageResponse | None:
    outbox = NotificationManagementService(db, settings).send_reminder_now(
        context, appointment_id, rule_id=payload.rule_id
    )
    if outbox is None:
        return None
    message, attempts = NotificationHistoryService(db).get_detail_by_outbox_id(context, outbox.id)
    return _serialize(context, message, attempts)


@patient_notifications_router.get("", response_model=NotificationMessageList)
def list_patient_notifications(
    patient_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> NotificationMessageList:
    items, total = NotificationHistoryService(db).list_for_patient(
        context, patient_id, limit=limit, offset=offset
    )
    return NotificationMessageList(
        items=[_serialize(context, item) for item in items], total=total, limit=limit, offset=offset
    )

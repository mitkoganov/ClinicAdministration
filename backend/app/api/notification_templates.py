import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.authorization import (
    NOTIFICATION_TEMPLATE_PREVIEW_REAL_ROLES,
    require_role,
)
from app.core.config import Settings, get_settings
from app.core.csrf import require_csrf
from app.core.tenant_context import TenantContext, get_tenant_context
from app.db.session import get_db
from app.schemas.notifications import (
    NotificationTemplateCreate,
    NotificationTemplateList,
    NotificationTemplatePreviewRequest,
    NotificationTemplatePreviewResponse,
    NotificationTemplateRead,
    NotificationTemplateUpdate,
)
from app.services.notification_management_service import NotificationManagementService
from app.services.notification_template_service import NotificationTemplateService

router = APIRouter(prefix="/api/v1/notification-templates", tags=["notifications"])


@router.get("", response_model=NotificationTemplateList)
def list_templates(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> NotificationTemplateList:
    items, total = NotificationTemplateService(db).list(context, limit=limit, offset=offset)
    return NotificationTemplateList(
        items=[NotificationTemplateRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=NotificationTemplateRead, dependencies=[Depends(require_csrf)])
def create_template(
    payload: NotificationTemplateCreate,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> NotificationTemplateRead:
    created = NotificationTemplateService(db).create(
        context,
        channel=payload.channel,
        event_type=payload.event_type,
        locale=payload.locale,
        subject=payload.subject,
        body=payload.body,
        enabled=payload.enabled,
    )
    return NotificationTemplateRead.model_validate(created)


@router.get("/{template_id}", response_model=NotificationTemplateRead)
def get_template(
    template_id: uuid.UUID,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> NotificationTemplateRead:
    template = NotificationTemplateService(db).get_by_id(context, template_id)
    return NotificationTemplateRead.model_validate(template)


@router.patch(
    "/{template_id}", response_model=NotificationTemplateRead, dependencies=[Depends(require_csrf)]
)
def update_template(
    template_id: uuid.UUID,
    payload: NotificationTemplateUpdate,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> NotificationTemplateRead:
    updated = NotificationTemplateService(db).update(
        context, template_id, payload.expected_version, values=payload.to_values()
    )
    return NotificationTemplateRead.model_validate(updated)


@router.post("/preview", response_model=NotificationTemplatePreviewResponse)
def preview_template(
    payload: NotificationTemplatePreviewRequest,
    context: TenantContext = Depends(get_tenant_context),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> NotificationTemplatePreviewResponse:
    if payload.appointment_id is not None:
        require_role(context, NOTIFICATION_TEMPLATE_PREVIEW_REAL_ROLES)
        rendered = NotificationManagementService(db, settings).preview_for_appointment(
            context,
            payload.appointment_id,
            channel=payload.channel.value,
            event_type=payload.event_type,
            locale=payload.locale,
        )
    else:
        rendered = NotificationTemplateService(db).preview_synthetic(
            context, channel=payload.channel, event_type=payload.event_type, locale=payload.locale
        )
    return NotificationTemplatePreviewResponse(subject=rendered.subject, body=rendered.body)

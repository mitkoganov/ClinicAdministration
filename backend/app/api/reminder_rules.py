import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.csrf import require_csrf
from app.core.tenant_context import TenantContext, get_tenant_context
from app.db.session import get_db
from app.schemas.notifications import (
    AppointmentReminderRuleCreate,
    AppointmentReminderRuleList,
    AppointmentReminderRuleRead,
    AppointmentReminderRuleUpdate,
    ReminderRuleVersionedActionRequest,
)
from app.services.reminder_rule_service import ReminderRuleService

router = APIRouter(prefix="/api/v1/reminder-rules", tags=["notifications"])


@router.get("", response_model=AppointmentReminderRuleList)
def list_reminder_rules(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> AppointmentReminderRuleList:
    items, total = ReminderRuleService(db).list(context, limit=limit, offset=offset)
    return AppointmentReminderRuleList(
        items=[AppointmentReminderRuleRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=AppointmentReminderRuleRead, dependencies=[Depends(require_csrf)])
def create_reminder_rule(
    payload: AppointmentReminderRuleCreate,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> AppointmentReminderRuleRead:
    created = ReminderRuleService(db).create(
        context,
        channel=payload.channel,
        offset_minutes=payload.offset_minutes,
        enabled=payload.enabled,
        priority=payload.priority,
    )
    return AppointmentReminderRuleRead.model_validate(created)


@router.patch(
    "/{rule_id}", response_model=AppointmentReminderRuleRead, dependencies=[Depends(require_csrf)]
)
def update_reminder_rule(
    rule_id: uuid.UUID,
    payload: AppointmentReminderRuleUpdate,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> AppointmentReminderRuleRead:
    updated = ReminderRuleService(db).update(
        context, rule_id, payload.expected_version, values=payload.to_values()
    )
    return AppointmentReminderRuleRead.model_validate(updated)


@router.post(
    "/{rule_id}/deactivate",
    response_model=AppointmentReminderRuleRead,
    dependencies=[Depends(require_csrf)],
)
def deactivate_reminder_rule(
    rule_id: uuid.UUID,
    payload: ReminderRuleVersionedActionRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> AppointmentReminderRuleRead:
    updated = ReminderRuleService(db).set_enabled(
        context, rule_id, payload.expected_version, enabled=False
    )
    return AppointmentReminderRuleRead.model_validate(updated)


@router.post(
    "/{rule_id}/reactivate",
    response_model=AppointmentReminderRuleRead,
    dependencies=[Depends(require_csrf)],
)
def reactivate_reminder_rule(
    rule_id: uuid.UUID,
    payload: ReminderRuleVersionedActionRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> AppointmentReminderRuleRead:
    updated = ReminderRuleService(db).set_enabled(
        context, rule_id, payload.expected_version, enabled=True
    )
    return AppointmentReminderRuleRead.model_validate(updated)

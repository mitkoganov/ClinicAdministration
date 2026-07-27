import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.audit import AuditEvent, AuditOutcome, emit_audit_event
from app.core.authorization import (
    NOTIFICATION_TEMPLATE_READ_ROLES,
    NOTIFICATION_TEMPLATE_WRITE_ROLES,
    require_role,
)
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, NotificationConflictError
from app.core.notification_rendering import (
    MAX_BODY_LENGTH_EMAIL,
    MAX_BODY_LENGTH_SMS,
    SYNTHETIC_PREVIEW_CONTEXT,
    RenderedContent,
    TemplateRenderError,
    TemplateValidationError,
    render_template,
    validate_template_content,
)
from app.core.tenant_context import TenantContext
from app.models.notification_common import NotificationChannel
from app.models.notification_template import NotificationTemplate
from app.repositories.notification_template import NotificationTemplateRepository
from app.services.notification_default_templates import get_default_template

_RESOURCE_TYPE = "notification_template"


def _max_body_length(channel: NotificationChannel) -> int:
    return MAX_BODY_LENGTH_SMS if channel == NotificationChannel.SMS else MAX_BODY_LENGTH_EMAIL


def _autoescape(channel: NotificationChannel) -> bool:
    return channel == NotificationChannel.EMAIL


@dataclass(frozen=True)
class ResolvedRender:
    rendered: RenderedContent
    template_id: uuid.UUID | None
    template_version: int | None


class NotificationTemplateService:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._repo = NotificationTemplateRepository(db)

    # --- Validation --------------------------------------------------

    def _validate(self, *, channel: NotificationChannel, subject: str | None, body: str) -> None:
        try:
            validate_template_content(
                subject=subject, body=body, channel_max_body_length=_max_body_length(channel)
            )
        except TemplateValidationError as exc:
            raise ConflictError(str(exc)) from exc
        try:
            render_template(
                subject=subject,
                body=body,
                context=SYNTHETIC_PREVIEW_CONTEXT,
                autoescape=_autoescape(channel),
            )
        except TemplateRenderError as exc:
            raise ConflictError(str(exc)) from exc

    # --- CRUD ----------------------------------------------------------

    def get_by_id(self, context: TenantContext, template_id: uuid.UUID) -> NotificationTemplate:
        require_role(context, NOTIFICATION_TEMPLATE_READ_ROLES)
        template = self._repo.get_by_id(context.tenant_id, template_id)
        if template is None:
            raise NotFoundError()
        return template

    def list(
        self, context: TenantContext, *, limit: int, offset: int
    ) -> tuple[list[NotificationTemplate], int]:
        require_role(context, NOTIFICATION_TEMPLATE_READ_ROLES)
        return self._repo.list_by_tenant(context.tenant_id, limit=limit, offset=offset)

    def create(
        self,
        context: TenantContext,
        *,
        channel: NotificationChannel,
        event_type: str,
        locale: str,
        subject: str | None,
        body: str,
        enabled: bool = True,
    ) -> NotificationTemplate:
        try:
            require_role(context, NOTIFICATION_TEMPLATE_WRITE_ROLES)
            self._validate(channel=channel, subject=subject, body=body)
        except (ForbiddenError, ConflictError):
            self._audit(context, "notification.template_created", AuditOutcome.REJECTED)
            raise

        template = NotificationTemplate(
            tenant_id=context.tenant_id,
            channel=channel,
            event_type=event_type,
            locale=locale,
            subject=subject,
            body=body,
            enabled=enabled,
            created_by_user_id=context.user_id,
        )
        try:
            created = self._repo.create(template)
        except Exception as exc:
            self._db.rollback()
            self._audit(context, "notification.template_created", AuditOutcome.REJECTED)
            raise NotificationConflictError(
                "A template already exists for this channel/event/locale.",
                code="notification_template_invalid",
            ) from exc

        self._db.commit()
        self._audit(context, "notification.template_created", AuditOutcome.SUCCESS, created.id)
        return created

    def update(
        self,
        context: TenantContext,
        template_id: uuid.UUID,
        expected_version: int,
        *,
        values: dict[str, object],
    ) -> NotificationTemplate:
        try:
            require_role(context, NOTIFICATION_TEMPLATE_WRITE_ROLES)
            existing = self._repo.get_by_id(context.tenant_id, template_id)
            if existing is None:
                raise NotFoundError()
            channel = values.get("channel", existing.channel)
            subject = values.get("subject", existing.subject)
            body = values.get("body", existing.body)
            assert isinstance(channel, NotificationChannel)
            assert isinstance(body, str)
            assert subject is None or isinstance(subject, str)
            self._validate(channel=channel, subject=subject, body=body)
        except (ForbiddenError, ConflictError, NotFoundError):
            self._audit(
                context, "notification.template_updated", AuditOutcome.REJECTED, template_id
            )
            raise

        updated = self._repo.update_with_version(
            context.tenant_id,
            template_id,
            expected_version,
            updated_by_user_id=context.user_id,
            values=values,
        )
        if updated is None:
            self._audit(
                context, "notification.template_updated", AuditOutcome.REJECTED, template_id
            )
            raise NotificationConflictError(
                "This template was modified by someone else. Reload and try again.",
                code="stale_version",
            )

        self._db.commit()
        self._audit(context, "notification.template_updated", AuditOutcome.SUCCESS, updated.id)
        return updated

    # --- Rendering -------------------------------------------------------

    def resolve_and_render(
        self,
        tenant_id: uuid.UUID,
        *,
        channel: NotificationChannel,
        event_type: str,
        locale: str,
        context: dict[str, str | None],
    ) -> ResolvedRender:
        """Tenant-override lookup first, falling back to the built-in
        default template - never a migration-inserted seed row (see
        "Templates"/"Default templates"). Raises `TemplateRenderError` if
        neither exists (a foundation-level configuration gap, never
        silently skipped)."""
        tenant_template = self._repo.get_enabled_by_dimensions(
            tenant_id, channel=channel, event_type=event_type, locale=locale
        )
        if tenant_template is not None:
            rendered = render_template(
                subject=tenant_template.subject,
                body=tenant_template.body,
                context=context,
                autoescape=_autoescape(channel),
            )
            return ResolvedRender(
                rendered=rendered,
                template_id=tenant_template.id,
                template_version=tenant_template.version,
            )

        default = get_default_template(channel, event_type)
        if default is None:
            raise TemplateRenderError(
                f"No template (tenant or default) for channel={channel.value} "
                f"event_type={event_type}."
            )
        subject, body = default
        rendered = render_template(
            subject=subject, body=body, context=context, autoescape=_autoescape(channel)
        )
        return ResolvedRender(rendered=rendered, template_id=None, template_version=None)

    def preview_synthetic(
        self, context: TenantContext, *, channel: NotificationChannel, event_type: str, locale: str
    ) -> RenderedContent:
        require_role(context, NOTIFICATION_TEMPLATE_READ_ROLES)
        resolved = self.resolve_and_render(
            context.tenant_id,
            channel=channel,
            event_type=event_type,
            locale=locale,
            context=dict(SYNTHETIC_PREVIEW_CONTEXT),
        )
        return resolved.rendered

    def _audit(
        self,
        context: TenantContext,
        event_type: str,
        outcome: AuditOutcome,
        template_id: uuid.UUID | None = None,
    ) -> None:
        emit_audit_event(
            AuditEvent(
                event_type=event_type,
                actor_user_id=context.user_id,
                target_resource_type=_RESOURCE_TYPE,
                outcome=outcome,
                tenant_id=context.tenant_id,
                target_resource_id=template_id,
            )
        )

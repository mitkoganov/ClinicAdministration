import pytest

from app.core.config import get_settings
from app.core.errors import NotificationConflictError
from app.core.tenant_context import TenantContext
from app.models.membership import MembershipRole, MembershipStatus
from app.models.notification_message import MessageStatus, NotificationMessage
from app.services.notification_management_service import NotificationManagementService
from tests.integration.test_appointments_api import _create

pytestmark = pytest.mark.integration


def _context(tenancy, calendar_tenancy) -> TenantContext:
    return TenantContext(
        user_id=tenancy.owner_a,
        tenant_id=tenancy.tenant_a.id,
        tenant_name=tenancy.tenant_a.name,
        membership_id=tenancy.tenant_a.id,  # placeholder id, not read by this test
        role=MembershipRole.OWNER,
        membership_status=MembershipStatus.ACTIVE,
    )


def test_send_confirmation_now_enqueues_manual_resend_event(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=30).json()
    context = _context(tenancy, calendar_tenancy)

    service = NotificationManagementService(db_session, get_settings())
    row = service.send_confirmation_now(context, created["id"])
    assert row is not None
    assert row.event_type == "notification.manual_resend"

    # A second identical manual send at the SAME appointment version is
    # idempotent (no duplicate row) - matches the automatic-enqueue
    # idempotency contract exactly.
    row_again = service.send_confirmation_now(context, created["id"])
    assert row_again is None


def test_resend_failed_message_requires_reason_and_failed_status(
    client, db_session, calendar_tenancy
):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=35).json()
    context = _context(tenancy, calendar_tenancy)

    message = (
        db_session.query(NotificationMessage)
        .filter(NotificationMessage.appointment_id == created["id"])
        .one()
    )
    service = NotificationManagementService(db_session, get_settings())

    # QUEUED (not yet FAILED) - rejected.
    with pytest.raises(NotificationConflictError):
        service.resend_failed_message(context, message.id, reason_category="test")

    # Mark it FAILED directly (simulating a completed dispatch attempt)
    # and confirm the resend path now succeeds and requires a reason.
    db_session.execute(
        NotificationMessage.__table__.update()
        .where(NotificationMessage.id == message.id)
        .values(status=MessageStatus.FAILED)
    )
    db_session.commit()

    from app.core.errors import ConflictError

    with pytest.raises(ConflictError):
        service.resend_failed_message(context, message.id, reason_category="")

    row = service.resend_failed_message(context, message.id, reason_category="patient requested")
    assert row is not None
    assert row.event_type == "notification.manual_resend"


def test_cancel_queued_message_marks_cancelled(client, db_session, calendar_tenancy):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=40).json()
    context = _context(tenancy, calendar_tenancy)

    message = (
        db_session.query(NotificationMessage)
        .filter(NotificationMessage.appointment_id == created["id"])
        .one()
    )
    service = NotificationManagementService(db_session, get_settings())
    cancelled = service.cancel_queued_message(context, message.id)
    assert cancelled.status == MessageStatus.CANCELLED


def test_preview_for_real_appointment_never_creates_outbox_row(
    client, db_session, calendar_tenancy
):
    tenancy = calendar_tenancy.tenancy
    created = _create(client, calendar_tenancy, tenancy.owner_a, minutes_ahead=45).json()
    context = _context(tenancy, calendar_tenancy)

    from sqlalchemy import func, select

    from app.models.notification_outbox import NotificationOutbox

    before = db_session.execute(select(func.count()).select_from(NotificationOutbox)).scalar_one()

    service = NotificationManagementService(db_session, get_settings())
    rendered = service.preview_for_appointment(
        context,
        created["id"],
        channel="email",
        event_type="appointment.confirmed",
        locale="bg-BG",
    )
    assert rendered.body

    after = db_session.execute(select(func.count()).select_from(NotificationOutbox)).scalar_one()
    assert after == before

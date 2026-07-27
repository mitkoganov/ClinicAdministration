import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base

# A crashed/hung worker's claim on a row is reclaimed after this long -
# see tasks/current/task.md "Claiming and lease recovery" - generous
# relative to any realistic single-send duration. A fixed foundation
# constant, not a per-tenant setting.
STALE_LEASE_MINUTES = 5

# Exponential-backoff ceiling - see "Retry policy". Backoff cannot grow
# unbounded even at a high attempt_count.
MAX_RETRY_BACKOFF_SECONDS = 3600


class OutboxStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class NotificationOutbox(Base):
    """The transactional outbox row - inserted in the SAME DB transaction
    as the business mutation that triggers it (see tasks/current/task.md
    "Atomic outbox enqueue"). `payload` holds only REFERENCES, never raw
    PII: appointment id, patient id if linked, event-specific metadata -
    never a phone/email/rendered body.

    `idempotency_key` is enforced unique per tenant by a DB constraint
    (never an application-only `exists()` check) - see "Idempotency".

    Claiming uses `FOR UPDATE SKIP LOCKED` (the first use of that clause
    in this codebase - see app.repositories.notification_outbox) followed
    by an atomic `UPDATE ... SET status='processing', locked_at=now(),
    locked_by=:worker_id`."""

    __tablename__ = "notification_outbox"
    __table_args__ = (
        Index(
            "uq_notification_outbox_tenant_idempotency_key",
            "tenant_id",
            "idempotency_key",
            unique=True,
        ),
        Index("ix_notification_outbox_tenant_id", "tenant_id"),
        Index("ix_notification_outbox_tenant_id_aggregate_id", "tenant_id", "aggregate_id"),
        # The exact index shape the claim query needs: PENDING rows
        # ordered by their due time.
        Index("ix_notification_outbox_status_available_at", "status", "available_at"),
        Index("ix_notification_outbox_locked_at", "locked_at"),
        CheckConstraint(
            "attempt_count >= 0", name="ck_notification_outbox_attempt_count_non_negative"
        ),
        CheckConstraint("max_attempts >= 1", name="ck_notification_outbox_max_attempts_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id"), nullable=False
    )
    aggregate_type: Mapped[str] = mapped_column(String(40), nullable=False)
    aggregate_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    event_type: Mapped[str] = mapped_column(String(60), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(300), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB(), nullable=False, default=dict)
    status: Mapped[OutboxStatus] = mapped_column(
        SAEnum(
            OutboxStatus,
            name="notification_outbox_status",
            native_enum=False,
            length=20,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=OutboxStatus.PENDING,
    )
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    # Copied from tenant settings at enqueue time, so a later settings
    # change doesn't retroactively alter an in-flight row's contract.
    max_attempts: Mapped[int] = mapped_column(Integer(), nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # A worker instance identifier (hostname+pid) - not a DB FK.
    locked_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

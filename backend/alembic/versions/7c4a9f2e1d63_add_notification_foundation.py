"""add notification foundation

Revision ID: 7c4a9f2e1d63
Revises: 3f1a9c7d2b6e
Create Date: 2026-07-27 09:00:00.000000

MED-007: appointment workflow and notifications foundation. Adds
`tenant_notification_settings`, `patient_communication_preferences`,
`appointment_reminder_rules`, `notification_templates`,
`notification_outbox`, `notification_messages`,
`notification_delivery_attempts`. No new column on `appointments` or
`patients`.

Existing tenants get a `tenant_notification_settings` row via an
APPLICATION-LEVEL get-or-create the first time any notification-aware
code path touches that tenant (see
app.services.notification_settings_service) - never a migration-time bulk
insert guessing at every existing tenant row.

Existing patients DO get a default `patient_communication_preferences`
row via a safe backfill in this migration - every value is a universal
default (email/sms enabled, every per-event toggle enabled, EMAIL
preferred channel), unlike duplicate-detection or identifier data, so
there is nothing tenant/patient-specific to get wrong.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "7c4a9f2e1d63"
down_revision: str | None = "3f1a9c7d2b6e"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None

_NOTIFICATION_CHANNEL_ENUM = sa.Enum(
    "email", "sms", "internal", name="notification_channel", native_enum=False, length=20
)


def upgrade() -> None:
    op.create_table(
        "tenant_notification_settings",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("notifications_enabled", sa.Boolean(), nullable=False),
        sa.Column("email_enabled", sa.Boolean(), nullable=False),
        sa.Column("sms_enabled", sa.Boolean(), nullable=False),
        sa.Column("automatic_confirmation_enabled", sa.Boolean(), nullable=False),
        sa.Column("appointment_created_notification_enabled", sa.Boolean(), nullable=False),
        sa.Column("confirmation_notification_enabled", sa.Boolean(), nullable=False),
        sa.Column("reschedule_notification_enabled", sa.Boolean(), nullable=False),
        sa.Column("cancellation_notification_enabled", sa.Boolean(), nullable=False),
        sa.Column("reminder_notifications_enabled", sa.Boolean(), nullable=False),
        sa.Column("default_preferred_channel", _NOTIFICATION_CHANNEL_ENUM, nullable=False),
        sa.Column("sender_display_name", sa.String(length=200), nullable=True),
        sa.Column("reminder_grace_minutes", sa.Integer(), nullable=False),
        sa.Column("max_retry_attempts", sa.Integer(), nullable=False),
        sa.Column("retry_backoff_base_seconds", sa.Integer(), nullable=False),
        sa.Column("worker_batch_size", sa.Integer(), nullable=False),
        sa.Column("default_locale", sa.String(length=10), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "reminder_grace_minutes BETWEEN 0 AND 1440",
            name="ck_tenant_notification_settings_reminder_grace_minutes_range",
        ),
        sa.CheckConstraint(
            "max_retry_attempts BETWEEN 1 AND 20",
            name="ck_tenant_notification_settings_max_retry_attempts_range",
        ),
        sa.CheckConstraint(
            "retry_backoff_base_seconds >= 1",
            name="ck_tenant_notification_settings_retry_backoff_positive",
        ),
        sa.CheckConstraint(
            "worker_batch_size BETWEEN 1 AND 200",
            name="ck_tenant_notification_settings_worker_batch_size_range",
        ),
        sa.CheckConstraint("version >= 1", name="ck_tenant_notification_settings_version_positive"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("tenant_id"),
    )

    op.create_table(
        "appointment_reminder_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("channel", _NOTIFICATION_CHANNEL_ENUM, nullable=False),
        sa.Column("offset_minutes", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("event_type", sa.String(length=60), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "offset_minutes BETWEEN 15 AND 43200",
            name="ck_appointment_reminder_rules_offset_range",
        ),
        sa.CheckConstraint("version >= 1", name="ck_appointment_reminder_rules_version_positive"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_appointment_reminder_rules_tenant_id",
        "appointment_reminder_rules",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        "uq_appointment_reminder_rules_tenant_channel_offset_active",
        "appointment_reminder_rules",
        ["tenant_id", "channel", "offset_minutes"],
        unique=True,
        postgresql_where=sa.text("enabled = true"),
    )

    op.create_table(
        "notification_templates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("channel", _NOTIFICATION_CHANNEL_ENUM, nullable=False),
        sa.Column("event_type", sa.String(length=60), nullable=False),
        sa.Column("locale", sa.String(length=10), nullable=False),
        sa.Column("subject", sa.String(length=200), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(subject) <= 200", name="ck_notification_templates_subject_length"
        ),
        sa.CheckConstraint(
            "length(body) <= (CASE WHEN channel = 'sms' THEN 1600 ELSE 4000 END)",
            name="ck_notification_templates_body_length",
        ),
        sa.CheckConstraint(
            "length(btrim(body)) > 0", name="ck_notification_templates_body_not_blank"
        ),
        sa.CheckConstraint("version >= 1", name="ck_notification_templates_version_positive"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_notification_templates_tenant_id", "notification_templates", ["tenant_id"], unique=False
    )
    op.create_index(
        "uq_notification_templates_tenant_channel_event_locale_enabled",
        "notification_templates",
        ["tenant_id", "channel", "event_type", "locale"],
        unique=True,
        postgresql_where=sa.text("enabled = true"),
    )

    op.create_table(
        "notification_outbox",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("aggregate_type", sa.String(length=40), nullable=False),
        sa.Column("aggregate_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=60), nullable=False),
        sa.Column("idempotency_key", sa.String(length=300), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "processing",
                "processed",
                "failed",
                "cancelled",
                name="notification_outbox_status",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_by", sa.String(length=200), nullable=True),
        sa.Column("last_error_code", sa.String(length=100), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "attempt_count >= 0", name="ck_notification_outbox_attempt_count_non_negative"
        ),
        sa.CheckConstraint(
            "max_attempts >= 1", name="ck_notification_outbox_max_attempts_positive"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_notification_outbox_tenant_id", "notification_outbox", ["tenant_id"], unique=False
    )
    op.create_index(
        "ix_notification_outbox_tenant_id_aggregate_id",
        "notification_outbox",
        ["tenant_id", "aggregate_id"],
        unique=False,
    )
    op.create_index(
        "ix_notification_outbox_status_available_at",
        "notification_outbox",
        ["status", "available_at"],
        unique=False,
    )
    op.create_index(
        "ix_notification_outbox_locked_at", "notification_outbox", ["locked_at"], unique=False
    )
    op.create_index(
        "uq_notification_outbox_tenant_idempotency_key",
        "notification_outbox",
        ["tenant_id", "idempotency_key"],
        unique=True,
    )

    op.create_table(
        "notification_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("patient_id", sa.Uuid(), nullable=True),
        sa.Column("appointment_id", sa.Uuid(), nullable=True),
        sa.Column("outbox_id", sa.Uuid(), nullable=False),
        sa.Column("channel", _NOTIFICATION_CHANNEL_ENUM, nullable=False),
        sa.Column("event_type", sa.String(length=60), nullable=False),
        sa.Column("template_id", sa.Uuid(), nullable=True),
        sa.Column("template_version", sa.Integer(), nullable=True),
        sa.Column("locale", sa.String(length=10), nullable=False),
        sa.Column("destination_ciphertext", sa.Text(), nullable=False),
        sa.Column("destination_masked", sa.String(length=320), nullable=False),
        sa.Column("subject_rendered", sa.String(length=200), nullable=True),
        sa.Column("body_rendered", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "queued",
                "sending",
                "sent",
                "delivered",
                "retry_scheduled",
                "failed",
                "cancelled",
                "skipped",
                name="notification_message_status",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(length=300), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "queued_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "length(destination_ciphertext) > 0",
            name="ck_notification_messages_destination_ciphertext_not_blank",
        ),
        sa.CheckConstraint(
            "length(destination_masked) > 0",
            name="ck_notification_messages_destination_masked_not_blank",
        ),
        sa.ForeignKeyConstraint(["appointment_id"], ["appointments.id"]),
        sa.ForeignKeyConstraint(["outbox_id"], ["notification_outbox.id"]),
        sa.ForeignKeyConstraint(["patient_id"], ["patients.id"]),
        sa.ForeignKeyConstraint(["template_id"], ["notification_templates.id"]),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_notification_messages_tenant_id", "notification_messages", ["tenant_id"], unique=False
    )
    op.create_index(
        "ix_notification_messages_tenant_id_appointment_id",
        "notification_messages",
        ["tenant_id", "appointment_id"],
        unique=False,
    )
    op.create_index(
        "ix_notification_messages_tenant_id_patient_id",
        "notification_messages",
        ["tenant_id", "patient_id"],
        unique=False,
    )
    op.create_index(
        "ix_notification_messages_outbox_id", "notification_messages", ["outbox_id"], unique=False
    )
    op.create_index(
        "ix_notification_messages_tenant_id_status",
        "notification_messages",
        ["tenant_id", "status"],
        unique=False,
    )

    op.create_table(
        "notification_delivery_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("transport", sa.String(length=60), nullable=False),
        sa.Column("provider_message_id", sa.String(length=200), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "outcome",
            sa.Enum(
                "success",
                "retryable_failure",
                "permanent_failure",
                "cancelled",
                name="notification_delivery_outcome",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("retryable", sa.Boolean(), nullable=False),
        sa.Column("error_code", sa.String(length=100), nullable=True),
        sa.Column("sanitized_error", sa.String(length=300), nullable=True),
        sa.Column("response_metadata", postgresql.JSONB(), nullable=True),
        sa.CheckConstraint(
            "attempt_number >= 1", name="ck_notification_delivery_attempts_attempt_number_positive"
        ),
        sa.ForeignKeyConstraint(["message_id"], ["notification_messages.id"]),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_notification_delivery_attempts_tenant_id",
        "notification_delivery_attempts",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        "ix_notification_delivery_attempts_message_id",
        "notification_delivery_attempts",
        ["message_id"],
        unique=False,
    )

    op.create_table(
        "patient_communication_preferences",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("patient_id", sa.Uuid(), nullable=False),
        sa.Column("email_enabled", sa.Boolean(), nullable=False),
        sa.Column("sms_enabled", sa.Boolean(), nullable=False),
        sa.Column("preferred_channel", _NOTIFICATION_CHANNEL_ENUM, nullable=False),
        sa.Column("appointment_created_notifications_enabled", sa.Boolean(), nullable=False),
        sa.Column("confirmation_notifications_enabled", sa.Boolean(), nullable=False),
        sa.Column("reminder_notifications_enabled", sa.Boolean(), nullable=False),
        sa.Column("reschedule_notifications_enabled", sa.Boolean(), nullable=False),
        sa.Column("cancellation_notifications_enabled", sa.Boolean(), nullable=False),
        sa.Column("locale", sa.String(length=10), nullable=True),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "version >= 1", name="ck_patient_communication_preferences_version_positive"
        ),
        sa.ForeignKeyConstraint(["patient_id"], ["patients.id"]),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_patient_communication_preferences_tenant_id",
        "patient_communication_preferences",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        "uq_patient_communication_preferences_patient",
        "patient_communication_preferences",
        ["patient_id"],
        unique=True,
    )

    # Safe backfill: one default-valued row per existing patient - every
    # value below is a universal default (never a tenant/patient-specific
    # inference), so there is nothing to get wrong (see this migration's
    # module docstring and tasks/current/task.md "Patient communication
    # preferences"/"Database and migration").
    op.execute(
        """
        INSERT INTO patient_communication_preferences (
            id, tenant_id, patient_id, email_enabled, sms_enabled,
            preferred_channel, appointment_created_notifications_enabled,
            confirmation_notifications_enabled, reminder_notifications_enabled,
            reschedule_notifications_enabled, cancellation_notifications_enabled,
            locale, updated_by_user_id, version, created_at, updated_at
        )
        SELECT
            gen_random_uuid(), p.tenant_id, p.id, true, true,
            'email', true, true, true, true, true,
            NULL, NULL, 1, now(), now()
        FROM patients AS p
        """
    )


def downgrade() -> None:
    op.drop_index(
        "uq_patient_communication_preferences_patient",
        table_name="patient_communication_preferences",
    )
    op.drop_index(
        "ix_patient_communication_preferences_tenant_id",
        table_name="patient_communication_preferences",
    )
    op.drop_table("patient_communication_preferences")

    op.drop_index(
        "ix_notification_delivery_attempts_message_id",
        table_name="notification_delivery_attempts",
    )
    op.drop_index(
        "ix_notification_delivery_attempts_tenant_id", table_name="notification_delivery_attempts"
    )
    op.drop_table("notification_delivery_attempts")

    op.drop_index("ix_notification_messages_tenant_id_status", table_name="notification_messages")
    op.drop_index("ix_notification_messages_outbox_id", table_name="notification_messages")
    op.drop_index(
        "ix_notification_messages_tenant_id_patient_id", table_name="notification_messages"
    )
    op.drop_index(
        "ix_notification_messages_tenant_id_appointment_id", table_name="notification_messages"
    )
    op.drop_index("ix_notification_messages_tenant_id", table_name="notification_messages")
    op.drop_table("notification_messages")

    op.drop_index("uq_notification_outbox_tenant_idempotency_key", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_locked_at", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_status_available_at", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_tenant_id_aggregate_id", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_tenant_id", table_name="notification_outbox")
    op.drop_table("notification_outbox")

    op.drop_index(
        "uq_notification_templates_tenant_channel_event_locale_enabled",
        table_name="notification_templates",
    )
    op.drop_index("ix_notification_templates_tenant_id", table_name="notification_templates")
    op.drop_table("notification_templates")

    op.drop_index(
        "uq_appointment_reminder_rules_tenant_channel_offset_active",
        table_name="appointment_reminder_rules",
    )
    op.drop_index(
        "ix_appointment_reminder_rules_tenant_id", table_name="appointment_reminder_rules"
    )
    op.drop_table("appointment_reminder_rules")

    op.drop_table("tenant_notification_settings")

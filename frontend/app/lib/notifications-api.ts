// Typed API client for MED-007 (Appointment Workflow and Notifications
// Foundation). Field names mirror the backend Pydantic schemas exactly
// (snake_case, no camelCase conversion), the same convention as
// app/lib/calendar-api.ts / app/lib/patients-api.ts.
//
// Frontend privacy (see tasks/current/task.md "Frontend privacy"): no
// destination plaintext ever appears in any type here - only
// `destination_masked`, the API's own precomputed masked form. No
// endpoint/type here accepts an arbitrary recipient.

import { apiFetch } from "./api";

export type NotificationChannel = "email" | "sms" | "internal";

// --- Tenant notification settings ---------------------------------------

export type TenantNotificationSettings = {
  tenant_id: string;
  notifications_enabled: boolean;
  email_enabled: boolean;
  sms_enabled: boolean;
  automatic_confirmation_enabled: boolean;
  appointment_created_notification_enabled: boolean;
  confirmation_notification_enabled: boolean;
  reschedule_notification_enabled: boolean;
  cancellation_notification_enabled: boolean;
  reminder_notifications_enabled: boolean;
  default_preferred_channel: NotificationChannel;
  sender_display_name: string | null;
  reminder_grace_minutes: number;
  max_retry_attempts: number;
  retry_backoff_base_seconds: number;
  worker_batch_size: number;
  default_locale: string;
  version: number;
  created_at: string;
  updated_at: string;
};

export function getNotificationSettings() {
  return apiFetch<TenantNotificationSettings>("/api/v1/notification-settings");
}

export function updateNotificationSettings(
  payload: { expected_version: number } & Partial<
    Omit<TenantNotificationSettings, "tenant_id" | "version" | "created_at" | "updated_at">
  >,
) {
  return apiFetch<TenantNotificationSettings>("/api/v1/notification-settings", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

// --- Reminder rules -------------------------------------------------------

export type AppointmentReminderRule = {
  id: string;
  tenant_id: string;
  channel: NotificationChannel;
  offset_minutes: number;
  enabled: boolean;
  event_type: string;
  priority: number;
  version: number;
  created_at: string;
  updated_at: string;
};

export type ReminderRuleList = {
  items: AppointmentReminderRule[];
  total: number;
  limit: number;
  offset: number;
};

export function listReminderRules(params: { limit?: number; offset?: number } = {}) {
  return apiFetch<ReminderRuleList>(`/api/v1/reminder-rules?${toQuery(params)}`);
}

export function createReminderRule(payload: {
  channel: NotificationChannel;
  offset_minutes: number;
  enabled?: boolean;
  priority?: number;
}) {
  return apiFetch<AppointmentReminderRule>("/api/v1/reminder-rules", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateReminderRule(
  id: string,
  payload: { expected_version: number; channel?: NotificationChannel; offset_minutes?: number; priority?: number },
) {
  return apiFetch<AppointmentReminderRule>(`/api/v1/reminder-rules/${id}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deactivateReminderRule(id: string, expected_version: number) {
  return apiFetch<AppointmentReminderRule>(`/api/v1/reminder-rules/${id}/deactivate`, {
    method: "POST",
    body: JSON.stringify({ expected_version }),
  });
}

export function reactivateReminderRule(id: string, expected_version: number) {
  return apiFetch<AppointmentReminderRule>(`/api/v1/reminder-rules/${id}/reactivate`, {
    method: "POST",
    body: JSON.stringify({ expected_version }),
  });
}

// --- Notification templates ------------------------------------------------

export type NotificationTemplate = {
  id: string;
  tenant_id: string;
  channel: NotificationChannel;
  event_type: string;
  locale: string;
  subject: string | null;
  body: string;
  enabled: boolean;
  version: number;
  created_at: string;
  updated_at: string;
};

export type NotificationTemplateList = {
  items: NotificationTemplate[];
  total: number;
  limit: number;
  offset: number;
};

// The explicit variable allowlist (see app.core.notification_rendering
// .ALLOWED_TEMPLATE_VARIABLES) - kept in sync manually since there is no
// runtime introspection endpoint for it in this foundation.
export const TEMPLATE_VARIABLE_ALLOWLIST = [
  "patient_display_name",
  "appointment_date",
  "appointment_time",
  "provider_display_name",
  "room_name",
  "service_type_name",
  "tenant_display_name",
  "cancellation_reason_category",
  "previous_appointment_date",
  "previous_appointment_time",
] as const;

export function listNotificationTemplates(params: { limit?: number; offset?: number } = {}) {
  return apiFetch<NotificationTemplateList>(`/api/v1/notification-templates?${toQuery(params)}`);
}

export function createNotificationTemplate(payload: {
  channel: NotificationChannel;
  event_type: string;
  locale?: string;
  subject?: string | null;
  body: string;
  enabled?: boolean;
}) {
  return apiFetch<NotificationTemplate>("/api/v1/notification-templates", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateNotificationTemplate(
  id: string,
  payload: { expected_version: number; subject?: string | null; body?: string; enabled?: boolean },
) {
  return apiFetch<NotificationTemplate>(`/api/v1/notification-templates/${id}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function previewNotificationTemplate(payload: {
  channel: NotificationChannel;
  event_type: string;
  locale?: string;
  appointment_id?: string | null;
}) {
  return apiFetch<{ subject: string | null; body: string }>(
    "/api/v1/notification-templates/preview",
    { method: "POST", body: JSON.stringify(payload) },
  );
}

// --- Notification messages / history ---------------------------------------

export type MessageStatus =
  | "queued"
  | "sending"
  | "sent"
  | "delivered"
  | "retry_scheduled"
  | "failed"
  | "cancelled"
  | "skipped";

// The restricted shape - always present. `body_rendered`/`subject_rendered`/
// `attempts` are present ONLY for a caller with body-visible roles - see
// NotificationMessageDetailRead on the backend. Always check for
// `undefined`, never assume presence (mirrors Patient's own contact-field
// convention).
export type NotificationMessage = {
  id: string;
  appointment_id: string | null;
  patient_id: string | null;
  channel: NotificationChannel;
  event_type: string;
  locale: string;
  destination_masked: string;
  status: MessageStatus;
  created_at: string;
  queued_at: string;
  sent_at: string | null;
  delivered_at: string | null;
  failed_at: string | null;
  cancelled_at: string | null;
  subject_rendered?: string | null;
  body_rendered?: string;
  attempts?: Array<{
    id: string;
    attempt_number: number;
    transport: string;
    started_at: string;
    completed_at: string | null;
    outcome: "success" | "retryable_failure" | "permanent_failure" | "cancelled";
    retryable: boolean;
    error_code: string | null;
    sanitized_error: string | null;
  }>;
};

export type NotificationMessageList = {
  items: NotificationMessage[];
  total: number;
  limit: number;
  offset: number;
};

export function listAppointmentNotifications(
  appointmentId: string,
  params: { limit?: number; offset?: number } = {},
) {
  return apiFetch<NotificationMessageList>(
    `/api/v1/appointments/${appointmentId}/notifications?${toQuery(params)}`,
  );
}

export function sendConfirmationNow(appointmentId: string) {
  return apiFetch<NotificationMessage | null>(
    `/api/v1/appointments/${appointmentId}/notifications/send`,
    { method: "POST" },
  );
}

export function sendReminderNow(appointmentId: string, ruleId?: string | null) {
  return apiFetch<NotificationMessage | null>(
    `/api/v1/appointments/${appointmentId}/notifications/reminder`,
    { method: "POST", body: JSON.stringify({ rule_id: ruleId ?? null }) },
  );
}

export function getNotification(id: string) {
  return apiFetch<NotificationMessage>(`/api/v1/notifications/${id}`);
}

export function retryNotification(id: string, reason_category: string) {
  return apiFetch<NotificationMessage>(`/api/v1/notifications/${id}/retry`, {
    method: "POST",
    body: JSON.stringify({ reason_category }),
  });
}

export function cancelNotification(id: string) {
  return apiFetch<NotificationMessage>(`/api/v1/notifications/${id}/cancel`, { method: "POST" });
}

export function listPatientNotifications(
  patientId: string,
  params: { limit?: number; offset?: number } = {},
) {
  return apiFetch<NotificationMessageList>(
    `/api/v1/patients/${patientId}/notifications?${toQuery(params)}`,
  );
}

// --- Patient communication preferences -------------------------------------

export type PatientCommunicationPreference = {
  id: string;
  patient_id: string;
  email_enabled: boolean;
  sms_enabled: boolean;
  preferred_channel: NotificationChannel;
  appointment_created_notifications_enabled: boolean;
  confirmation_notifications_enabled: boolean;
  reminder_notifications_enabled: boolean;
  reschedule_notifications_enabled: boolean;
  cancellation_notifications_enabled: boolean;
  locale: string | null;
  version: number;
  created_at: string;
  updated_at: string;
};

export function getCommunicationPreferences(patientId: string) {
  return apiFetch<PatientCommunicationPreference>(
    `/api/v1/patients/${patientId}/communication-preferences`,
  );
}

export function updateCommunicationPreferences(
  patientId: string,
  payload: { expected_version: number } & Partial<
    Omit<PatientCommunicationPreference, "id" | "patient_id" | "version" | "created_at" | "updated_at">
  >,
) {
  return apiFetch<PatientCommunicationPreference>(
    `/api/v1/patients/${patientId}/communication-preferences`,
    { method: "PATCH", body: JSON.stringify(payload) },
  );
}

function toQuery(params: Record<string, string | number | boolean | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) {
      search.set(key, String(value));
    }
  }
  return search.toString();
}

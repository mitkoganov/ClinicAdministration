"use client";

import { useCallback, useEffect, useState } from "react";
import { apiFetch, errorMessage } from "../../lib/api";
import {
  getNotificationSettings,
  updateNotificationSettings,
  type NotificationChannel,
  type TenantNotificationSettings,
} from "../../lib/notifications-api";
import { canEditNotificationSettings, canViewNotificationSettings, type MembershipRole } from "../../lib/notifications-policy";

type ClinicContext = { role: MembershipRole };

type State =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; settings: TenantNotificationSettings; viewerRole: MembershipRole };

export default function NotificationSettingsPage() {
  const [state, setState] = useState<State>({ kind: "loading" });
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const load = useCallback(() => {
    Promise.all([getNotificationSettings(), apiFetch<ClinicContext>("/api/v1/clinic")])
      .then(([settings, clinic]) => setState({ kind: "loaded", settings, viewerRole: clinic.role }))
      .catch((error: unknown) => setState({ kind: "error", message: errorMessage(error) }));
  }, []);

  useEffect(() => {
    queueMicrotask(load);
    window.addEventListener("dev-identity-changed", load);
    return () => window.removeEventListener("dev-identity-changed", load);
  }, [load]);

  if (state.kind === "loading") {
    return <p>Loading...</p>;
  }
  if (state.kind === "error") {
    return <p role="alert">Error: {state.message}</p>;
  }
  if (!canViewNotificationSettings(state.viewerRole)) {
    return <p role="alert">You do not have permission to view notification settings.</p>;
  }

  const { settings, viewerRole } = state;
  const editable = canEditNotificationSettings(viewerRole);

  async function toggle(field: keyof TenantNotificationSettings, value: boolean) {
    if (!editable) return;
    setSubmitting(true);
    setFormError(null);
    try {
      const updated = await updateNotificationSettings({
        expected_version: settings.version,
        [field]: value,
      });
      setState({ kind: "loaded", settings: updated, viewerRole });
    } catch (error: unknown) {
      // A 409 stale_version means someone else changed it - reload to
      // show the current state rather than silently overwriting it.
      setFormError(errorMessage(error));
      load();
    } finally {
      setSubmitting(false);
    }
  }

  async function setChannel(channel: NotificationChannel) {
    if (!editable) return;
    setSubmitting(true);
    setFormError(null);
    try {
      const updated = await updateNotificationSettings({
        expected_version: settings.version,
        default_preferred_channel: channel,
      });
      setState({ kind: "loaded", settings: updated, viewerRole });
    } catch (error: unknown) {
      setFormError(errorMessage(error));
      load();
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <section>
      <h2>Notification settings</h2>
      {formError ? <p role="alert">{formError}</p> : null}
      <fieldset disabled={!editable || submitting} style={{ display: "grid", gap: "0.5rem" }}>
        <label>
          <input
            type="checkbox"
            checked={settings.notifications_enabled}
            onChange={(e) => toggle("notifications_enabled", e.target.checked)}
          />
          Notifications enabled
        </label>
        <label>
          <input
            type="checkbox"
            checked={settings.email_enabled}
            onChange={(e) => toggle("email_enabled", e.target.checked)}
          />
          Email channel enabled
        </label>
        <label>
          <input
            type="checkbox"
            checked={settings.sms_enabled}
            onChange={(e) => toggle("sms_enabled", e.target.checked)}
          />
          SMS channel enabled
        </label>
        <label>
          <input
            type="checkbox"
            checked={settings.automatic_confirmation_enabled}
            onChange={(e) => toggle("automatic_confirmation_enabled", e.target.checked)}
          />
          Automatically confirm new appointments
        </label>
        <label>
          <input
            type="checkbox"
            checked={settings.appointment_created_notification_enabled}
            onChange={(e) => toggle("appointment_created_notification_enabled", e.target.checked)}
          />
          Notify on appointment created
        </label>
        <label>
          <input
            type="checkbox"
            checked={settings.confirmation_notification_enabled}
            onChange={(e) => toggle("confirmation_notification_enabled", e.target.checked)}
          />
          Notify on confirmation
        </label>
        <label>
          <input
            type="checkbox"
            checked={settings.reschedule_notification_enabled}
            onChange={(e) => toggle("reschedule_notification_enabled", e.target.checked)}
          />
          Notify on reschedule
        </label>
        <label>
          <input
            type="checkbox"
            checked={settings.cancellation_notification_enabled}
            onChange={(e) => toggle("cancellation_notification_enabled", e.target.checked)}
          />
          Notify on cancellation
        </label>
        <label>
          <input
            type="checkbox"
            checked={settings.reminder_notifications_enabled}
            onChange={(e) => toggle("reminder_notifications_enabled", e.target.checked)}
          />
          Reminders enabled
        </label>
        <label>
          Default preferred channel:{" "}
          <select
            value={settings.default_preferred_channel}
            onChange={(e) => setChannel(e.target.value as NotificationChannel)}
          >
            <option value="email">Email</option>
            <option value="sms">SMS</option>
          </select>
        </label>
      </fieldset>
      <p>Version: {settings.version}</p>
    </section>
  );
}

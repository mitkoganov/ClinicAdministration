"use client";

// Appointment notification-history panel (see tasks/current/task.md
// "Frontend" - appointment detail gains a notification-history panel).
// Only ever displays what the API already returned for this caller's
// role - `body_rendered`/`attempts` are simply absent (never fetched
// separately, never decrypted client-side) for a restricted caller (see
// app.api.notifications._serialize). Only `destination_masked` is ever
// shown - never a plaintext destination, never written to
// localStorage/sessionStorage, never logged to the console.

import { useCallback, useEffect, useState } from "react";
import { errorMessage } from "../lib/api";
import {
  cancelNotification,
  listAppointmentNotifications,
  retryNotification,
  sendConfirmationNow,
  sendReminderNow,
  type NotificationMessage,
} from "../lib/notifications-api";
import { canSendOrResend, canViewRenderedBody, type MembershipRole } from "../lib/notifications-policy";

export function NotificationHistoryPanel({
  appointmentId,
  viewerRole,
}: {
  appointmentId: string;
  viewerRole: MembershipRole;
}) {
  const [messages, setMessages] = useState<NotificationMessage[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  const load = useCallback(() => {
    listAppointmentNotifications(appointmentId, { limit: 50 })
      .then((result) => setMessages(result.items))
      .catch((error: unknown) => setLoadError(errorMessage(error)));
  }, [appointmentId]);

  useEffect(() => {
    load();
  }, [load]);

  const canSend = canSendOrResend(viewerRole);
  const showBody = canViewRenderedBody(viewerRole);

  async function handleSendConfirmation() {
    setPending(true);
    setActionError(null);
    try {
      await sendConfirmationNow(appointmentId);
      load();
    } catch (error: unknown) {
      setActionError(errorMessage(error));
    } finally {
      setPending(false);
    }
  }

  async function handleSendReminder() {
    setPending(true);
    setActionError(null);
    try {
      await sendReminderNow(appointmentId);
      load();
    } catch (error: unknown) {
      setActionError(errorMessage(error));
    } finally {
      setPending(false);
    }
  }

  async function handleRetry(messageId: string) {
    const reason = window.prompt("Reason for resending:");
    if (!reason || !reason.trim()) {
      return;
    }
    setPending(true);
    setActionError(null);
    try {
      await retryNotification(messageId, reason.trim());
      load();
    } catch (error: unknown) {
      setActionError(errorMessage(error));
    } finally {
      setPending(false);
    }
  }

  async function handleCancel(messageId: string) {
    setPending(true);
    setActionError(null);
    try {
      await cancelNotification(messageId);
      load();
    } catch (error: unknown) {
      setActionError(errorMessage(error));
    } finally {
      setPending(false);
    }
  }

  if (loadError) {
    return <p role="alert">Could not load notification history: {loadError}</p>;
  }
  if (messages === null) {
    return <p>Loading notification history...</p>;
  }

  return (
    <div style={{ marginTop: "0.5rem", borderTop: "1px solid #ddd", paddingTop: "0.5rem" }}>
      <h4>Notifications</h4>
      {actionError ? <p role="alert">{actionError}</p> : null}
      {canSend ? (
        <div style={{ display: "flex", gap: "0.5rem", marginBottom: "0.5rem" }}>
          <button type="button" disabled={pending} onClick={handleSendConfirmation}>
            Send confirmation now
          </button>
          <button type="button" disabled={pending} onClick={handleSendReminder}>
            Send reminder now
          </button>
        </div>
      ) : null}
      {messages.length === 0 ? (
        <p>No notifications for this appointment yet.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Channel</th>
              <th>Event</th>
              <th>Destination</th>
              <th>Status</th>
              <th>Queued</th>
              {canSend ? <th>Actions</th> : null}
            </tr>
          </thead>
          <tbody>
            {messages.map((message) => (
              <tr key={message.id} data-testid="notification-history-row" data-message-id={message.id} data-event-type={message.event_type}>
                <td>{message.channel}</td>
                <td>{message.event_type}</td>
                <td>{message.destination_masked}</td>
                <td data-testid="notification-status">{message.status}</td>
                <td>{message.queued_at}</td>
                {canSend ? (
                  <td style={{ display: "flex", gap: "0.25rem" }}>
                    {message.status === "failed" ? (
                      <button type="button" disabled={pending} onClick={() => handleRetry(message.id)}>
                        Resend
                      </button>
                    ) : null}
                    {message.status === "queued" || message.status === "retry_scheduled" ? (
                      <button type="button" disabled={pending} onClick={() => handleCancel(message.id)}>
                        Cancel
                      </button>
                    ) : null}
                  </td>
                ) : null}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {showBody
        ? null
        : messages.length > 0 && <p style={{ opacity: 0.7 }}>Rendered message content hidden for your role.</p>}
    </div>
  );
}

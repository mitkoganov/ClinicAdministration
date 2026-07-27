"use client";

import { useCallback, useEffect, useState } from "react";
import { apiFetch, errorMessage } from "../../lib/api";
import {
  TEMPLATE_VARIABLE_ALLOWLIST,
  createNotificationTemplate,
  listNotificationTemplates,
  previewNotificationTemplate,
  updateNotificationTemplate,
  type NotificationChannel,
  type NotificationTemplate,
} from "../../lib/notifications-api";
import { canEditTemplates, canViewTemplates, type MembershipRole } from "../../lib/notifications-policy";

type ClinicContext = { role: MembershipRole };

type State =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; templates: NotificationTemplate[]; viewerRole: MembershipRole };

export default function NotificationTemplatesPage() {
  const [state, setState] = useState<State>({ kind: "loading" });
  const [channel, setChannel] = useState<NotificationChannel>("email");
  const [eventType, setEventType] = useState("appointment.created");
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  // Preview state is deliberately cleared on every reload/navigation-away
  // (see tasks/current/task.md "Frontend privacy") - never persisted to
  // localStorage/sessionStorage.
  const [previewBody, setPreviewBody] = useState<string | null>(null);

  const load = useCallback(() => {
    Promise.all([listNotificationTemplates({ limit: 200 }), apiFetch<ClinicContext>("/api/v1/clinic")])
      .then(([templates, clinic]) =>
        setState({ kind: "loaded", templates: templates.items, viewerRole: clinic.role }),
      )
      .catch((error: unknown) => setState({ kind: "error", message: errorMessage(error) }));
  }, []);

  useEffect(() => {
    queueMicrotask(load);
    window.addEventListener("dev-identity-changed", load);
    return () => {
      window.removeEventListener("dev-identity-changed", load);
      setPreviewBody(null); // clear sensitive-ish preview state on unmount
    };
  }, [load]);

  if (state.kind === "loading") return <p>Loading...</p>;
  if (state.kind === "error") return <p role="alert">Error: {state.message}</p>;
  if (!canViewTemplates(state.viewerRole)) {
    return <p role="alert">You do not have permission to view templates.</p>;
  }

  const { templates, viewerRole } = state;
  const editable = canEditTemplates(viewerRole);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!body.trim()) return;
    setSubmitting(true);
    setFormError(null);
    try {
      await createNotificationTemplate({
        channel,
        event_type: eventType,
        subject: subject.trim() || null,
        body,
      });
      setSubject("");
      setBody("");
      load();
    } catch (error: unknown) {
      setFormError(errorMessage(error));
    } finally {
      setSubmitting(false);
    }
  }

  async function handleToggleEnabled(template: NotificationTemplate) {
    setSubmitting(true);
    setFormError(null);
    try {
      await updateNotificationTemplate(template.id, {
        expected_version: template.version,
        enabled: !template.enabled,
      });
      load();
    } catch (error: unknown) {
      setFormError(errorMessage(error));
    } finally {
      setSubmitting(false);
    }
  }

  async function handlePreview() {
    setFormError(null);
    try {
      const result = await previewNotificationTemplate({ channel, event_type: eventType });
      setPreviewBody(result.body);
    } catch (error: unknown) {
      setFormError(errorMessage(error));
    }
  }

  return (
    <section>
      <h2>Notification templates</h2>
      <details>
        <summary>Allowed template variables</summary>
        <ul>
          {TEMPLATE_VARIABLE_ALLOWLIST.map((name) => (
            <li key={name}>
              <code>{`{{ ${name} }}`}</code>
            </li>
          ))}
        </ul>
        <p>Any other variable reference is rejected as an unknown variable when the template is saved.</p>
      </details>
      {formError ? <p role="alert">{formError}</p> : null}
      {editable ? (
        <form onSubmit={handleCreate} style={{ display: "grid", gap: "0.5rem", marginBottom: "1rem" }}>
          <select value={channel} onChange={(e) => setChannel(e.target.value as NotificationChannel)}>
            <option value="email">Email</option>
            <option value="sms">SMS</option>
          </select>
          <input value={eventType} onChange={(e) => setEventType(e.target.value)} placeholder="event_type" />
          <input value={subject} onChange={(e) => setSubject(e.target.value)} placeholder="Subject (email only)" />
          <textarea value={body} onChange={(e) => setBody(e.target.value)} placeholder="Body" rows={4} />
          <div style={{ display: "flex", gap: "0.5rem" }}>
            <button type="submit" disabled={submitting}>
              Save template
            </button>
            <button type="button" onClick={handlePreview}>
              Preview (synthetic)
            </button>
          </div>
        </form>
      ) : null}
      {previewBody !== null ? (
        <div role="status">
          <strong>Preview:</strong> {previewBody}
        </div>
      ) : null}
      <table>
        <thead>
          <tr>
            <th>Channel</th>
            <th>Event</th>
            <th>Locale</th>
            <th>Enabled</th>
            {editable ? <th>Actions</th> : null}
          </tr>
        </thead>
        <tbody>
          {templates.map((template) => (
            <tr key={template.id}>
              <td>{template.channel}</td>
              <td>{template.event_type}</td>
              <td>{template.locale}</td>
              <td>{template.enabled ? "yes" : "no"}</td>
              {editable ? (
                <td>
                  <button type="button" disabled={submitting} onClick={() => handleToggleEnabled(template)}>
                    {template.enabled ? "Disable" : "Enable"}
                  </button>
                </td>
              ) : null}
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

"use client";

import { useCallback, useEffect, useState } from "react";
import { apiFetch, errorMessage } from "../../lib/api";
import {
  createReminderRule,
  deactivateReminderRule,
  listReminderRules,
  reactivateReminderRule,
  type AppointmentReminderRule,
  type NotificationChannel,
} from "../../lib/notifications-api";
import { canEditReminderRules, canViewReminderRules, type MembershipRole } from "../../lib/notifications-policy";

type ClinicContext = { role: MembershipRole };

type State =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; rules: AppointmentReminderRule[]; viewerRole: MembershipRole };

const MIN_OFFSET_MINUTES = 15;
const MAX_OFFSET_MINUTES = 43200;

export default function ReminderRulesPage() {
  const [state, setState] = useState<State>({ kind: "loading" });
  const [channel, setChannel] = useState<NotificationChannel>("email");
  const [offsetMinutes, setOffsetMinutes] = useState(60);
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const load = useCallback(() => {
    Promise.all([listReminderRules({ limit: 200 }), apiFetch<ClinicContext>("/api/v1/clinic")])
      .then(([rules, clinic]) => setState({ kind: "loaded", rules: rules.items, viewerRole: clinic.role }))
      .catch((error: unknown) => setState({ kind: "error", message: errorMessage(error) }));
  }, []);

  useEffect(() => {
    queueMicrotask(load);
    window.addEventListener("dev-identity-changed", load);
    return () => window.removeEventListener("dev-identity-changed", load);
  }, [load]);

  if (state.kind === "loading") return <p>Loading...</p>;
  if (state.kind === "error") return <p role="alert">Error: {state.message}</p>;
  if (!canViewReminderRules(state.viewerRole)) {
    return <p role="alert">You do not have permission to view reminder rules.</p>;
  }

  const { rules, viewerRole } = state;
  const editable = canEditReminderRules(viewerRole);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    // Client-side mirror of the backend's ge=15/le=43200 bound - the
    // backend still re-validates authoritatively.
    if (offsetMinutes < MIN_OFFSET_MINUTES || offsetMinutes > MAX_OFFSET_MINUTES) {
      setFormError(`offset_minutes must be between ${MIN_OFFSET_MINUTES} and ${MAX_OFFSET_MINUTES}.`);
      return;
    }
    setSubmitting(true);
    setFormError(null);
    try {
      await createReminderRule({ channel, offset_minutes: offsetMinutes });
      load();
    } catch (error: unknown) {
      setFormError(errorMessage(error));
    } finally {
      setSubmitting(false);
    }
  }

  async function handleToggle(rule: AppointmentReminderRule) {
    setSubmitting(true);
    setFormError(null);
    try {
      if (rule.enabled) {
        await deactivateReminderRule(rule.id, rule.version);
      } else {
        await reactivateReminderRule(rule.id, rule.version);
      }
      load();
    } catch (error: unknown) {
      setFormError(errorMessage(error));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <section>
      <h2>Reminder rules</h2>
      {formError ? <p role="alert">{formError}</p> : null}
      {editable ? (
        <form onSubmit={handleCreate} style={{ display: "flex", gap: "0.5rem", marginBottom: "1rem" }}>
          <select value={channel} onChange={(e) => setChannel(e.target.value as NotificationChannel)}>
            <option value="email">Email</option>
            <option value="sms">SMS</option>
          </select>
          <input
            type="number"
            min={MIN_OFFSET_MINUTES}
            max={MAX_OFFSET_MINUTES}
            value={offsetMinutes}
            onChange={(e) => setOffsetMinutes(Number(e.target.value))}
          />
          <button type="submit" disabled={submitting}>
            Add rule
          </button>
        </form>
      ) : null}
      <table>
        <thead>
          <tr>
            <th>Channel</th>
            <th>Offset (minutes)</th>
            <th>Enabled</th>
            {editable ? <th>Actions</th> : null}
          </tr>
        </thead>
        <tbody>
          {rules.map((rule) => (
            <tr key={rule.id}>
              <td>{rule.channel}</td>
              <td>{rule.offset_minutes}</td>
              <td>{rule.enabled ? "yes" : "no"}</td>
              {editable ? (
                <td>
                  <button type="button" disabled={submitting} onClick={() => handleToggle(rule)}>
                    {rule.enabled ? "Deactivate" : "Reactivate"}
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

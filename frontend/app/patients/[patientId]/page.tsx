"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { apiFetch, errorMessage } from "../../lib/api";
import type { Appointment } from "../../lib/calendar-api";
import {
  archivePatient,
  getPatient,
  getPatientAppointments,
  reactivatePatient,
  updatePatient,
  type Patient,
} from "../../lib/patients-api";
import { canArchivePatient, canEditPatient, type MembershipRole } from "../../lib/patients-policy";
import {
  getCommunicationPreferences,
  updateCommunicationPreferences,
  type NotificationChannel,
  type PatientCommunicationPreference,
} from "../../lib/notifications-api";
import { canEditCommunicationPreferences } from "../../lib/notifications-policy";
import { IdentityBanner } from "../../settings/identity-banner";
import { SessionStatus } from "../../settings/session-status";

type Clinic = { role: MembershipRole };

type LoadState =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | {
      kind: "loaded";
      patient: Patient;
      viewerRole: MembershipRole;
      appointments: Appointment[];
      preferences: PatientCommunicationPreference;
    };

export default function PatientProfilePage() {
  const params = useParams<{ patientId: string }>();
  const patientId = params.patientId;
  const [state, setState] = useState<LoadState>({ kind: "loading" });
  const [actionError, setActionError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  const load = useCallback(() => {
    Promise.all([
      getPatient(patientId),
      apiFetch<Clinic>("/api/v1/clinic"),
      getPatientAppointments(patientId, { limit: 20 }),
      getCommunicationPreferences(patientId),
    ])
      .then(([patient, clinic, appointments, preferences]) =>
        setState({
          kind: "loaded",
          patient,
          viewerRole: clinic.role,
          appointments: appointments.items,
          preferences,
        }),
      )
      .catch((error: unknown) => setState({ kind: "error", message: errorMessage(error) }));
  }, [patientId]);

  useEffect(() => {
    queueMicrotask(load);
    window.addEventListener("dev-identity-changed", load);
    return () => window.removeEventListener("dev-identity-changed", load);
  }, [load]);

  if (state.kind === "loading") {
    return <p>Loading patient…</p>;
  }
  if (state.kind === "error") {
    return <p>Could not load patient: {state.message}</p>;
  }

  const { patient, viewerRole, appointments, preferences } = state;
  const canEdit = canEditPatient(viewerRole);
  const canLifecycle = canArchivePatient(viewerRole);
  const canEditPreferences = canEditCommunicationPreferences(viewerRole);
  const hasContactVisibility = patient.primary_phone !== undefined;

  async function togglePreference(field: keyof PatientCommunicationPreference, value: boolean) {
    if (!canEditPreferences) return;
    setPending(true);
    setActionError(null);
    try {
      await updateCommunicationPreferences(patient.id, {
        expected_version: preferences.version,
        [field]: value,
      });
      load();
    } catch (error: unknown) {
      setActionError(errorMessage(error));
      load(); // stale_version - reload to show the current state
    } finally {
      setPending(false);
    }
  }

  async function setPreferredChannel(channel: NotificationChannel) {
    if (!canEditPreferences) return;
    setPending(true);
    setActionError(null);
    try {
      await updateCommunicationPreferences(patient.id, {
        expected_version: preferences.version,
        preferred_channel: channel,
      });
      load();
    } catch (error: unknown) {
      setActionError(errorMessage(error));
      load();
    } finally {
      setPending(false);
    }
  }

  async function handleArchiveToggle() {
    setPending(true);
    setActionError(null);
    try {
      if (patient.status === "active") {
        const reason = window.prompt("Archive reason (optional):") ?? undefined;
        await archivePatient(patient.id, { expected_version: patient.version, archive_reason: reason || null });
      } else {
        await reactivatePatient(patient.id, patient.version);
      }
      load();
    } catch (error: unknown) {
      setActionError(errorMessage(error));
    } finally {
      setPending(false);
    }
  }

  async function handleQuickEdit() {
    const city = window.prompt("City:", patient.city ?? "");
    if (city === null) {
      return;
    }
    setPending(true);
    setActionError(null);
    try {
      await updatePatient(patient.id, { expected_version: patient.version, city: city || null });
      load();
    } catch (error: unknown) {
      setActionError(errorMessage(error));
    } finally {
      setPending(false);
    }
  }

  return (
    <main style={{ fontFamily: "system-ui, sans-serif", padding: "2rem", maxWidth: 800 }}>
      <h1>
        {patient.preferred_name || `${patient.first_name} ${patient.last_name}`} ({patient.patient_number})
      </h1>
      <SessionStatus />
      <nav style={{ marginBottom: "1rem" }}>
        <Link href="/patients">Patient registry</Link> | <Link href="/calendar">Calendar</Link>
      </nav>
      <IdentityBanner />

      {actionError && <p role="alert">{actionError}</p>}

      <section style={{ marginBottom: "1rem" }}>
        <h2>Identity</h2>
        <div>Status: {patient.status}</div>
        <div>Date of birth: {patient.date_of_birth ?? "—"}</div>
        <div>Administrative sex: {patient.administrative_sex ?? "—"}</div>
      </section>

      <section style={{ marginBottom: "1rem" }}>
        <h2>Contact</h2>
        {hasContactVisibility ? (
          <>
            <div>Phone: {patient.primary_phone ?? "—"}</div>
            <div>Secondary phone: {patient.secondary_phone ?? "—"}</div>
            <div>Email: {patient.email ?? "—"}</div>
            <div>
              Address: {[patient.address_line1, patient.city, patient.postal_code].filter(Boolean).join(", ") || "—"}
            </div>
            {canEdit && (
              <button type="button" disabled={pending} onClick={handleQuickEdit} style={{ marginTop: "0.5rem" }}>
                Edit city
              </button>
            )}
          </>
        ) : (
          <p style={{ opacity: 0.7 }}>Contact details hidden for your role.</p>
        )}
      </section>

      <section style={{ marginBottom: "1rem" }}>
        <h2>Identifiers</h2>
        {patient.identifiers.length === 0 && <p>No identifiers on file.</p>}
        <ul>
          {patient.identifiers.map((identifier) => (
            <li key={identifier.id}>
              {identifier.identifier_type.toUpperCase()}: {identifier.masked_suffix} ({identifier.status})
            </li>
          ))}
        </ul>
      </section>

      {canLifecycle && (
        <section style={{ marginBottom: "1rem" }}>
          <button type="button" disabled={pending} onClick={handleArchiveToggle}>
            {patient.status === "active" ? "Archive patient" : "Reactivate patient"}
          </button>
        </section>
      )}

      <section style={{ marginBottom: "1rem" }}>
        <h2>Communication preferences</h2>
        {/* Transactional preferences only - never a marketing-consent
            concept (see tasks/current/task.md "Patient communication
            preferences"). */}
        <fieldset disabled={!canEditPreferences || pending} style={{ display: "grid", gap: "0.4rem" }}>
          <label>
            <input
              type="checkbox"
              checked={preferences.email_enabled}
              onChange={(e) => togglePreference("email_enabled", e.target.checked)}
            />
            Email enabled
          </label>
          <label>
            <input
              type="checkbox"
              checked={preferences.sms_enabled}
              onChange={(e) => togglePreference("sms_enabled", e.target.checked)}
            />
            SMS enabled
          </label>
          <label>
            Preferred channel:{" "}
            <select
              value={preferences.preferred_channel}
              onChange={(e) => setPreferredChannel(e.target.value as NotificationChannel)}
            >
              <option value="email">Email</option>
              <option value="sms">SMS</option>
            </select>
          </label>
          <label>
            <input
              type="checkbox"
              checked={preferences.appointment_created_notifications_enabled}
              onChange={(e) => togglePreference("appointment_created_notifications_enabled", e.target.checked)}
            />
            Notify when an appointment is created
          </label>
          <label>
            <input
              type="checkbox"
              checked={preferences.confirmation_notifications_enabled}
              onChange={(e) => togglePreference("confirmation_notifications_enabled", e.target.checked)}
            />
            Notify on confirmation
          </label>
          <label>
            <input
              type="checkbox"
              checked={preferences.reminder_notifications_enabled}
              onChange={(e) => togglePreference("reminder_notifications_enabled", e.target.checked)}
            />
            Reminders enabled
          </label>
          <label>
            <input
              type="checkbox"
              checked={preferences.reschedule_notifications_enabled}
              onChange={(e) => togglePreference("reschedule_notifications_enabled", e.target.checked)}
            />
            Notify on reschedule
          </label>
          <label>
            <input
              type="checkbox"
              checked={preferences.cancellation_notifications_enabled}
              onChange={(e) => togglePreference("cancellation_notifications_enabled", e.target.checked)}
            />
            Notify on cancellation
          </label>
        </fieldset>
      </section>

      <section>
        <h2>Appointment history</h2>
        {appointments.length === 0 && <p>No appointments on file.</p>}
        <ul>
          {appointments.map((a) => (
            <li key={a.id}>
              {a.starts_at} — {a.status}
            </li>
          ))}
        </ul>
      </section>
    </main>
  );
}

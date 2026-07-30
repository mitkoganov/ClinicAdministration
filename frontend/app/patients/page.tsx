"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { apiFetch, errorMessage } from "../lib/api";
import {
  getConfiguredEnvironmentName,
  isInternalTestEnvironment,
} from "../lib/internal-test-environment";
import { createPatient, listPatients, type Patient, type PatientCreatePayload } from "../lib/patients-api";
import { canCreatePatient, type MembershipRole } from "../lib/patients-policy";
import { IdentityBanner } from "../settings/identity-banner";
import { SessionStatus } from "../settings/session-status";

type Clinic = { role: MembershipRole };

type ListState =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; patients: Patient[]; total: number; viewerRole: MembershipRole };

const PAGE_SIZE = 25;

export default function PatientsPage() {
  const [state, setState] = useState<ListState>({ kind: "loading" });
  const [query, setQuery] = useState("");
  const [includeArchived, setIncludeArchived] = useState(false);
  const [offset, setOffset] = useState(0);
  const [showCreateForm, setShowCreateForm] = useState(false);

  const load = useCallback(() => {
    setState((prev) => (prev.kind === "loaded" ? prev : { kind: "loading" }));
    Promise.all([
      listPatients({
        query: query.trim().length >= 2 ? query.trim() : undefined,
        status: includeArchived ? "archived" : undefined,
        limit: PAGE_SIZE,
        offset,
      }),
      apiFetch<Clinic>("/api/v1/clinic"),
    ])
      .then(([page, clinic]) =>
        setState({ kind: "loaded", patients: page.items, total: page.total, viewerRole: clinic.role }),
      )
      .catch((error: unknown) => setState({ kind: "error", message: errorMessage(error) }));
  }, [query, includeArchived, offset]);

  useEffect(() => {
    queueMicrotask(load);
    window.addEventListener("dev-identity-changed", load);
    return () => window.removeEventListener("dev-identity-changed", load);
  }, [load]);

  const canCreate = state.kind === "loaded" && canCreatePatient(state.viewerRole);

  return (
    <main style={{ fontFamily: "system-ui, sans-serif", padding: "2rem", maxWidth: 900 }}>
      <h1>Patient registry</h1>
      <SessionStatus />
      <nav style={{ marginBottom: "1rem" }}>
        <Link href="/calendar">Calendar</Link>
      </nav>
      <IdentityBanner />

      <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", margin: "1rem 0", flexWrap: "wrap" }}>
        <input
          value={query}
          onChange={(e) => {
            setOffset(0);
            setQuery(e.target.value);
          }}
          placeholder="Search by name (min 2 characters)…"
          style={{ padding: "0.25rem", minWidth: 280 }}
        />
        <label>
          <input
            type="checkbox"
            checked={includeArchived}
            onChange={(e) => {
              setOffset(0);
              setIncludeArchived(e.target.checked);
            }}
          />{" "}
          Show archived only
        </label>
        {canCreate && (
          <button type="button" data-testid="patient-create-button" onClick={() => setShowCreateForm((v) => !v)}>
            {showCreateForm ? "Close" : "New patient"}
          </button>
        )}
      </div>

      {showCreateForm && (
        <CreatePatientForm
          onCreated={(patient) => {
            setShowCreateForm(false);
            load();
            window.location.assign(`/patients/${patient.id}`);
          }}
        />
      )}

      {state.kind === "loading" && <p>Loading patients…</p>}
      {state.kind === "error" && <p>Could not load patients: {state.message}</p>}
      {state.kind === "loaded" && (
        <>
          <table style={{ width: "100%", borderCollapse: "collapse" }}>
            <thead>
              <tr>
                <th style={{ textAlign: "left" }}>Patient number</th>
                <th style={{ textAlign: "left" }}>Name</th>
                <th style={{ textAlign: "left" }}>Status</th>
                <th style={{ textAlign: "left" }}>Contact</th>
              </tr>
            </thead>
            <tbody>
              {state.patients.map((p) => (
                <tr key={p.id} data-testid="patient-row" data-patient-id={p.id}>
                  <td>
                    <Link href={`/patients/${p.id}`}>{p.patient_number}</Link>
                  </td>
                  <td>{p.preferred_name || `${p.first_name} ${p.last_name}`}</td>
                  <td>{p.status}</td>
                  <td>{p.primary_phone ?? (p.primary_phone === undefined ? "hidden for your role" : "—")}</td>
                </tr>
              ))}
              {state.patients.length === 0 && (
                <tr>
                  <td colSpan={4}>No patients found.</td>
                </tr>
              )}
            </tbody>
          </table>
          <div style={{ display: "flex", gap: "0.5rem", marginTop: "0.5rem" }}>
            <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
              Previous
            </button>
            <button type="button" disabled={offset + PAGE_SIZE >= state.total} onClick={() => setOffset(offset + PAGE_SIZE)}>
              Next
            </button>
            <span>
              {offset + 1}-{Math.min(offset + PAGE_SIZE, state.total)} of {state.total}
            </span>
          </div>
        </>
      )}
    </main>
  );
}

function CreatePatientForm({ onCreated }: { onCreated: (patient: Patient) => void }) {
  const [firstName, setFirstName] = useState("");
  const [lastName, setLastName] = useState("");
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [dateOfBirth, setDateOfBirth] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [duplicateOverride, setDuplicateOverride] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const payload: PatientCreatePayload = {
        first_name: firstName.trim(),
        last_name: lastName.trim(),
        primary_phone: phone.trim() || null,
        email: email.trim() || null,
        date_of_birth: dateOfBirth || null,
        duplicate_override: duplicateOverride,
        override_reason: duplicateOverride ? "confirmed_different_person" : undefined,
      };
      const patient = await createPatient(payload);
      onCreated(patient);
    } catch (err: unknown) {
      const message = errorMessage(err);
      if (message.toLowerCase().includes("duplicate")) {
        setDuplicateOverride(true);
      }
      setError(message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} style={{ border: "1px solid #ccc", padding: "1rem", borderRadius: 4, marginBottom: "1rem" }}>
      <h3>New patient</h3>
      {isInternalTestEnvironment(getConfiguredEnvironmentName()) && (
        <p role="alert" data-testid="synthetic-data-warning" style={{ color: "#7a1f1f", fontWeight: 600 }}>
          Use only fictional information here — do not enter real names, national identifiers,
          phone numbers, or email addresses.
        </p>
      )}
      <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", marginBottom: "0.5rem" }}>
        <input data-testid="patient-form-first-name" value={firstName} onChange={(e) => setFirstName(e.target.value)} placeholder="First name" style={{ padding: "0.25rem" }} />
        <input data-testid="patient-form-last-name" value={lastName} onChange={(e) => setLastName(e.target.value)} placeholder="Last name" style={{ padding: "0.25rem" }} />
        <input data-testid="patient-form-phone" value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="Phone" style={{ padding: "0.25rem" }} />
        <input data-testid="patient-form-email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="Email" style={{ padding: "0.25rem" }} />
        <input type="date" value={dateOfBirth} onChange={(e) => setDateOfBirth(e.target.value)} />
      </div>
      {duplicateOverride && (
        <p role="alert" style={{ color: "#a33" }}>
          A likely duplicate was found. Submitting again will create the patient anyway (override recorded).
        </p>
      )}
      <button type="submit" data-testid="patient-submit" disabled={submitting || !firstName.trim() || !lastName.trim()}>
        {submitting ? "Creating…" : duplicateOverride ? "Create anyway" : "Create"}
      </button>
      {error && !duplicateOverride && <p role="alert">{error}</p>}
    </form>
  );
}

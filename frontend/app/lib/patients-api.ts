// Typed API client for MED-006 (Patient Registry). Field names mirror the
// backend Pydantic schemas exactly (snake_case, no camelCase conversion),
// the same convention as app/lib/calendar-api.ts.

import { apiFetch } from "./api";

export type PatientStatus = "active" | "archived";
export type PatientAdministrativeSex = "female" | "male" | "other" | "unknown";
export type PatientIdentifierType = "egn" | "lnch" | "foreign" | "other";
export type PatientIdentifierStatus = "active" | "superseded";

export type PatientIdentifierMasked = {
  id: string;
  identifier_type: PatientIdentifierType;
  masked_suffix: string;
  issuing_country: string | null;
  status: PatientIdentifierStatus;
  created_at: string;
};

// The full detail shape. Contact fields (primary_phone/secondary_phone/
// email/address_line1/address_line2/city/postal_code/country_code/
// archive_reason) are present only for PATIENT_CONTACT_VISIBLE_ROLES -
// absent (not merely null) for a restricted caller (e.g. AUDITOR). Always
// check for `undefined`, never assume presence.
export type Patient = {
  id: string;
  patient_number: string;
  first_name: string;
  middle_name: string | null;
  last_name: string;
  preferred_name: string | null;
  date_of_birth: string | null;
  administrative_sex: PatientAdministrativeSex | null;
  status: PatientStatus;
  archived_at: string | null;
  duplicate_of_patient_id: string | null;
  version: number;
  created_at: string;
  updated_at: string;
  identifiers: PatientIdentifierMasked[];
  primary_phone?: string | null;
  secondary_phone?: string | null;
  email?: string | null;
  address_line1?: string | null;
  address_line2?: string | null;
  city?: string | null;
  postal_code?: string | null;
  country_code?: string | null;
  notes?: string | null;
  archive_reason?: string | null;
};

export type PatientList = { items: Patient[]; total: number; limit: number; offset: number };

export function listPatients(
  params: {
    query?: string;
    patient_number?: string;
    phone?: string;
    email?: string;
    date_of_birth?: string;
    status?: PatientStatus;
    limit?: number;
    offset?: number;
  } = {},
) {
  return apiFetch<PatientList>(`/api/v1/patients?${toQuery(params)}`);
}

export function getPatient(id: string) {
  return apiFetch<Patient>(`/api/v1/patients/${id}`);
}

export type PatientCreatePayload = {
  first_name: string;
  last_name: string;
  middle_name?: string | null;
  preferred_name?: string | null;
  date_of_birth?: string | null;
  administrative_sex?: PatientAdministrativeSex | null;
  primary_phone?: string | null;
  secondary_phone?: string | null;
  email?: string | null;
  address_line1?: string | null;
  address_line2?: string | null;
  city?: string | null;
  postal_code?: string | null;
  country_code?: string | null;
  notes?: string | null;
  duplicate_override?: boolean;
  override_reason?: string | null;
};

export function createPatient(payload: PatientCreatePayload) {
  return apiFetch<Patient>("/api/v1/patients", { method: "POST", body: JSON.stringify(payload) });
}

export function updatePatient(id: string, payload: { expected_version: number } & Partial<PatientCreatePayload>) {
  return apiFetch<Patient>(`/api/v1/patients/${id}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function archivePatient(id: string, payload: { expected_version: number; archive_reason?: string | null }) {
  return apiFetch<Patient>(`/api/v1/patients/${id}/archive`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function reactivatePatient(id: string, expected_version: number) {
  return apiFetch<Patient>(`/api/v1/patients/${id}/reactivate`, {
    method: "POST",
    body: JSON.stringify({ expected_version }),
  });
}

export function getPatientAppointments(id: string, params: { limit?: number; offset?: number } = {}) {
  return apiFetch<import("./calendar-api").AppointmentList>(
    `/api/v1/patients/${id}/appointments?${toQuery(params)}`,
  );
}

export type DuplicateCandidate = {
  patient_id: string;
  patient_number: string;
  display_name: string;
  date_of_birth: string | null;
  masked_phone: string | null;
  masked_email: string | null;
  match_reasons: string[];
  confidence_score: number;
  status: PatientStatus;
};

export function checkDuplicates(payload: {
  first_name: string;
  last_name: string;
  primary_phone?: string | null;
  secondary_phone?: string | null;
  email?: string | null;
  date_of_birth?: string | null;
}) {
  return apiFetch<{ candidates: DuplicateCandidate[] }>("/api/v1/patients/duplicate-check", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function addPatientIdentifier(
  patientId: string,
  payload: {
    expected_version: number;
    identifier_type: PatientIdentifierType;
    value: string;
    issuing_country?: string | null;
  },
) {
  return apiFetch<PatientIdentifierMasked>(`/api/v1/patients/${patientId}/identifiers`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function replacePatientIdentifier(
  patientId: string,
  identifierId: string,
  payload: { expected_version: number; value: string },
) {
  return apiFetch<PatientIdentifierMasked>(
    `/api/v1/patients/${patientId}/identifiers/${identifierId}/replace`,
    { method: "POST", body: JSON.stringify(payload) },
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

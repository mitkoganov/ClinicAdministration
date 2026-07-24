// Frontend-only convenience checks mirroring the backend's authoritative
// role sets (see app.core.authorization PATIENT_*_ROLES) - purely for
// hiding/showing controls; the backend remains the real enforcement
// boundary regardless of what this module returns.

export type MembershipRole = "owner" | "manager" | "operator" | "content_editor" | "auditor";

const PATIENT_WRITE_ROLES = new Set<MembershipRole>(["owner", "manager", "operator"]);
const PATIENT_LIFECYCLE_ROLES = new Set<MembershipRole>(["owner", "manager"]);
const PATIENT_IDENTIFIER_WRITE_ROLES = new Set<MembershipRole>(["owner", "manager"]);
const PATIENT_READ_ROLES = new Set<MembershipRole>(["owner", "manager", "operator", "auditor"]);

export function canCreatePatient(role: MembershipRole): boolean {
  return PATIENT_WRITE_ROLES.has(role);
}

export function canEditPatient(role: MembershipRole): boolean {
  return PATIENT_WRITE_ROLES.has(role);
}

export function canArchivePatient(role: MembershipRole): boolean {
  return PATIENT_LIFECYCLE_ROLES.has(role);
}

export function canReplaceIdentifier(role: MembershipRole): boolean {
  return PATIENT_IDENTIFIER_WRITE_ROLES.has(role);
}

export function canReadPatients(role: MembershipRole): boolean {
  return PATIENT_READ_ROLES.has(role);
}

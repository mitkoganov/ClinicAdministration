// Frontend-only convenience checks mirroring the backend's authoritative
// role sets (see app.core.authorization NOTIFICATION_*_ROLES /
// REMINDER_RULE_*_ROLES) - purely for hiding/showing controls; the
// backend remains the real enforcement boundary regardless of what this
// module returns.

export type MembershipRole = "owner" | "manager" | "operator" | "content_editor" | "auditor";

const NOTIFICATION_SETTINGS_READ_ROLES = new Set<MembershipRole>([
  "owner",
  "manager",
  "operator",
  "auditor",
]);
const NOTIFICATION_SETTINGS_WRITE_ROLES = new Set<MembershipRole>(["owner", "manager"]);
const NOTIFICATION_TEMPLATE_READ_ROLES = new Set<MembershipRole>([
  "owner",
  "manager",
  "operator",
  "content_editor",
  "auditor",
]);
const NOTIFICATION_TEMPLATE_WRITE_ROLES = new Set<MembershipRole>([
  "owner",
  "manager",
  "content_editor",
]);
const NOTIFICATION_HISTORY_READ_ROLES = new Set<MembershipRole>([
  "owner",
  "manager",
  "operator",
  "auditor",
]);
const NOTIFICATION_SEND_ROLES = new Set<MembershipRole>(["owner", "manager", "operator"]);
const NOTIFICATION_BODY_VISIBLE_ROLES = new Set<MembershipRole>([
  "owner",
  "manager",
  "operator",
]);
const NOTIFICATION_TEMPLATE_PREVIEW_REAL_ROLES = new Set<MembershipRole>([
  "owner",
  "manager",
  "operator",
]);
const REMINDER_RULE_READ_ROLES = NOTIFICATION_SETTINGS_READ_ROLES;
const REMINDER_RULE_WRITE_ROLES = NOTIFICATION_SETTINGS_WRITE_ROLES;
const NOTIFICATION_PREFERENCE_WRITE_ROLES = new Set<MembershipRole>([
  "owner",
  "manager",
  "operator",
]);

export function canViewNotificationSettings(role: MembershipRole): boolean {
  return NOTIFICATION_SETTINGS_READ_ROLES.has(role);
}

export function canEditNotificationSettings(role: MembershipRole): boolean {
  return NOTIFICATION_SETTINGS_WRITE_ROLES.has(role);
}

export function canViewReminderRules(role: MembershipRole): boolean {
  return REMINDER_RULE_READ_ROLES.has(role);
}

export function canEditReminderRules(role: MembershipRole): boolean {
  return REMINDER_RULE_WRITE_ROLES.has(role);
}

export function canViewTemplates(role: MembershipRole): boolean {
  return NOTIFICATION_TEMPLATE_READ_ROLES.has(role);
}

export function canEditTemplates(role: MembershipRole): boolean {
  return NOTIFICATION_TEMPLATE_WRITE_ROLES.has(role);
}

export function canPreviewRealAppointment(role: MembershipRole): boolean {
  return NOTIFICATION_TEMPLATE_PREVIEW_REAL_ROLES.has(role);
}

export function canViewNotificationHistory(role: MembershipRole): boolean {
  return NOTIFICATION_HISTORY_READ_ROLES.has(role);
}

export function canSendOrResend(role: MembershipRole): boolean {
  return NOTIFICATION_SEND_ROLES.has(role);
}

export function canViewRenderedBody(role: MembershipRole): boolean {
  return NOTIFICATION_BODY_VISIBLE_ROLES.has(role);
}

export function canEditCommunicationPreferences(role: MembershipRole): boolean {
  return NOTIFICATION_PREFERENCE_WRITE_ROLES.has(role);
}

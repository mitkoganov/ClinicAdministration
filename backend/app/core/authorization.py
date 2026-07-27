"""Reusable authorization primitives.

`require_role` is the authoritative check: services call it directly so they
remain independently safe even if a caller bypasses or omits the API-layer
dependency. `require_roles(...)` is the FastAPI dependency factory used at
the API layer purely as an early-rejection convenience on top of the same
check — it is not itself the authorization boundary.
"""

import uuid
from collections.abc import Callable

from fastapi import Depends

from app.core.errors import ForbiddenError
from app.core.tenant_context import TenantContext, get_tenant_context
from app.models.membership import MembershipRole

READ_ROLES: frozenset[MembershipRole] = frozenset(MembershipRole)
WRITE_ROLES: frozenset[MembershipRole] = frozenset(
    {
        MembershipRole.OWNER,
        MembershipRole.MANAGER,
        MembershipRole.OPERATOR,
        MembershipRole.CONTENT_EDITOR,
    }
)
DELETE_ROLES: frozenset[MembershipRole] = frozenset({MembershipRole.OWNER, MembershipRole.MANAGER})

# --- MED-003: clinic and staff administration -----------------------------
# Only the owner may edit clinic settings (the membership role matrix in
# task.md gives managers view-only access to clinic settings).
CLINIC_WRITE_ROLES: frozenset[MembershipRole] = frozenset({MembershipRole.OWNER})
# Operators and content editors get no staff-roster visibility in this
# slice (task.md scopes operator staff visibility down to "the minimum
# staff information explicitly required by the application", which no
# current feature needs yet - see ARCHITECTURE.md's MED-003 section for the
# documented limitation).
STAFF_READ_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.AUDITOR}
)
STAFF_MANAGE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER}
)

# --- MED-005: appointments and calendar foundation -------------------------
# "Provider" is not a MembershipRole - it is a fact (a ProviderSchedule/
# Appointment row referencing that user_id), not a permission grant. Every
# active tenant member, regardless of role, may always view/act on a
# calendar filtered to THEMSELVES as the provider (a bare identity check
# performed at the service layer, not expressed as a role set here).
CALENDAR_READ_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.OPERATOR, MembershipRole.AUDITOR}
)
CALENDAR_WRITE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.OPERATOR}
)
CALENDAR_CONFIG_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER}
)
CALENDAR_OVERRIDE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER}
)
# Roles permitted to see the full patient contact snapshot (phone/email).
# AUDITOR may read the calendar but never the contact snapshot itself -
# see tasks/current/task.md "Patient contact visibility". CONTENT_EDITOR
# has no calendar permission at all in this task.
CALENDAR_CONTACT_VISIBLE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.OPERATOR}
)

# --- MED-006: patient registry foundation ----------------------------------
# CONTENT_EDITOR gets zero patient registry access anywhere, mirroring its
# existing zero calendar access. AUDITOR is read-only, masked everywhere,
# mirroring CALENDAR_CONTACT_VISIBLE_ROLES excluding AUDITOR for the exact
# same reason. See tasks/current/task.md "Authorization matrix".
PATIENT_READ_ROLES: frozenset[MembershipRole] = frozenset(
    {
        MembershipRole.OWNER,
        MembershipRole.MANAGER,
        MembershipRole.OPERATOR,
        MembershipRole.AUDITOR,
    }
)
PATIENT_WRITE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.OPERATOR}
)
# National-identifier replacement is more sensitive than a general contact
# edit - narrower than PATIENT_WRITE_ROLES, mirroring CALENDAR_CONFIG_ROLES
# reserving the most sensitive administrative actions to OWNER/MANAGER even
# where OPERATOR otherwise has broad write access.
PATIENT_IDENTIFIER_WRITE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER}
)
PATIENT_LIFECYCLE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER}
)
PATIENT_DUPLICATE_OVERRIDE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER}
)
# Roles permitted to see raw patient contact fields (phone/email/address) -
# mirrors CALENDAR_CONTACT_VISIBLE_ROLES exactly.
PATIENT_CONTACT_VISIBLE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.OPERATOR}
)

# --- MED-007: appointment workflow and notifications foundation -----------
# See tasks/current/task.md "Authorization matrix". CONTENT_EDITOR gets
# template read/write ONLY - no destination, no history, no send authority,
# no PII - a narrow, deliberate exception to the "CONTENT_EDITOR has zero
# PII access" pattern MED-006 established, because template content
# (subject/body with placeholder variables, never a rendered instance with
# real PII) is not patient data. AUDITOR sees masked/redacted history only,
# never a rendered body, mirroring PATIENT_CONTACT_VISIBLE_ROLES excluding
# AUDITOR for the same reason.
NOTIFICATION_SETTINGS_READ_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.OPERATOR, MembershipRole.AUDITOR}
)
NOTIFICATION_SETTINGS_WRITE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER}
)
NOTIFICATION_TEMPLATE_READ_ROLES: frozenset[MembershipRole] = READ_ROLES
NOTIFICATION_TEMPLATE_WRITE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.CONTENT_EDITOR}
)
NOTIFICATION_HISTORY_READ_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.OPERATOR, MembershipRole.AUDITOR}
)
NOTIFICATION_SEND_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.OPERATOR}
)
# Roles permitted to see the rendered message body / unmasked destination -
# AUDITOR is deliberately excluded (masked/redacted history only), mirroring
# CALENDAR_CONTACT_VISIBLE_ROLES/PATIENT_CONTACT_VISIBLE_ROLES exactly.
NOTIFICATION_BODY_VISIBLE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.OPERATOR}
)
# Preview against a REAL appointment's context requires the same visibility
# as the rendered body itself (never a bypass of patient-visibility rules
# via the preview endpoint) - CONTENT_EDITOR may preview only the synthetic
# context, never a real appointment's.
NOTIFICATION_TEMPLATE_PREVIEW_REAL_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.OPERATOR}
)
# Reminder rules follow the same read/write split as tenant notification
# settings (an OWNER/MANAGER-only configuration surface, OPERATOR/AUDITOR
# read-only, CONTENT_EDITOR none).
REMINDER_RULE_READ_ROLES: frozenset[MembershipRole] = NOTIFICATION_SETTINGS_READ_ROLES
REMINDER_RULE_WRITE_ROLES: frozenset[MembershipRole] = NOTIFICATION_SETTINGS_WRITE_ROLES
# Patient communication preferences are edited by the same roles that can
# already write a patient's contact info (PATIENT_WRITE_ROLES) - never
# CONTENT_EDITOR/AUDITOR.
NOTIFICATION_PREFERENCE_WRITE_ROLES: frozenset[MembershipRole] = frozenset(
    {MembershipRole.OWNER, MembershipRole.MANAGER, MembershipRole.OPERATOR}
)


def require_calendar_read_or_self(
    context: TenantContext | None, requested_provider_user_id: uuid.UUID
) -> None:
    """Task.md authorization matrix: "View own calendar (self as
    provider) | any active member (self-scoped only)". Every active
    tenant member may always view a calendar (including availability)
    filtered to themselves as the provider, regardless of role - a bare
    identity check (`provider_user_id == current user_id`), never a
    broader grant. Viewing another provider's calendar/availability still
    requires `CALENDAR_READ_ROLES`. Fails closed exactly like
    `require_role`: a missing context is rejected the same way a
    disallowed combination is."""
    if context is None:
        raise ForbiddenError("Not permitted to perform this action.")
    if context.user_id == requested_provider_user_id:
        return
    require_role(context, CALENDAR_READ_ROLES)


def require_role(context: TenantContext | None, allowed: frozenset[MembershipRole]) -> None:
    """Fails closed: a missing context is rejected the same way a
    disallowed role is - a controlled `ForbiddenError`, never an
    `AttributeError`/500. Never reveals *why* a caller was rejected (no
    role, tenant, or membership details in the message).

    A `TenantContext` with an inactive membership cannot reach this
    function through the normal resolution path: `get_tenant_context` /
    `app.services.tenant_service.resolve_tenant_context` only ever
    construct one from a membership that already passed an active-status
    check, so there is no separate inactive-membership branch to enforce
    here without duplicating that invariant redundantly."""
    if context is None or context.role not in allowed:
        raise ForbiddenError("Not permitted to perform this action.")


def require_roles(*allowed: MembershipRole) -> Callable[[TenantContext], TenantContext]:
    allowed_set = frozenset(allowed)

    def _dependency(context: TenantContext = Depends(get_tenant_context)) -> TenantContext:
        require_role(context, allowed_set)
        return context

    return _dependency

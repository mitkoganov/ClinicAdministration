// MED-008: shared API-level helpers for the role/tenant-isolation E2E
// scenarios - these deliberately call the backend directly (never
// through the UI) so a failure proves the BACKEND enforces the
// restriction, not merely that a button is hidden (see
// tasks/current/task.md "Role E2E scenarios").

import type { APIRequestContext } from "@playwright/test";
import { BACKEND_URL } from "./accounts";

export async function apiLogin(
  request: APIRequestContext,
  account: { email: string; password: string },
): Promise<void> {
  const response = await request.post(`${BACKEND_URL}/api/v1/auth/login`, {
    data: { email: account.email, password: account.password },
  });
  if (!response.ok()) {
    throw new Error(`login failed for ${account.email}: HTTP ${response.status()}`);
  }
}

async function csrfToken(request: APIRequestContext): Promise<string> {
  const state = await request.storageState();
  const cookie = state.cookies.find((c) => c.name === "csrf_token");
  if (!cookie) {
    throw new Error("no csrf_token cookie present - login must run first");
  }
  return cookie.value;
}

export async function selectFirstClinic(request: APIRequestContext): Promise<string> {
  const clinics = await request.get(`${BACKEND_URL}/api/v1/auth/clinics`);
  if (!clinics.ok()) {
    throw new Error(`fetching clinics failed: HTTP ${clinics.status()}`);
  }
  const body = (await clinics.json()) as { items: Array<{ tenant_id: string }> };
  if (body.items.length === 0) {
    throw new Error("account has no clinic memberships");
  }
  const tenantId = body.items[0].tenant_id;
  const token = await csrfToken(request);
  const response = await request.post(`${BACKEND_URL}/api/v1/auth/select-clinic`, {
    data: { tenant_id: tenantId },
    headers: { "X-CSRF-Token": token },
  });
  if (!response.ok()) {
    throw new Error(`select-clinic failed: HTTP ${response.status()}`);
  }
  return tenantId;
}

export async function authedGet(request: APIRequestContext, path: string) {
  return request.get(`${BACKEND_URL}${path}`);
}

export async function authedPost(request: APIRequestContext, path: string, data: unknown) {
  const token = await csrfToken(request);
  return request.post(`${BACKEND_URL}${path}`, { data, headers: { "X-CSRF-Token": token } });
}

export async function authedPatch(request: APIRequestContext, path: string, data: unknown) {
  const token = await csrfToken(request);
  return request.patch(`${BACKEND_URL}${path}`, { data, headers: { "X-CSRF-Token": token } });
}

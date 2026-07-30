// MED-008: the internal test environment's own identity signal - a
// pure decision function, never inferred from `NODE_ENV` (the frontend's
// PRODUCTION build is used on purpose in this environment - see
// tasks/current/task.md "Internal test banner"). The compose overlay
// (docker-compose.test-env.yml) sets `NEXT_PUBLIC_ENVIRONMENT_NAME=test`
// explicitly; a hypothetical future real deployment target would never
// set this value, so the banner/warning below can never leak there.

export const INTERNAL_TEST_ENVIRONMENT_NAME = "test";

export function isInternalTestEnvironment(environmentName: string | undefined): boolean {
  return environmentName === INTERNAL_TEST_ENVIRONMENT_NAME;
}

export function getConfiguredEnvironmentName(): string | undefined {
  return process.env.NEXT_PUBLIC_ENVIRONMENT_NAME;
}

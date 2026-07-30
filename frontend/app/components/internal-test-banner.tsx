import {
  getConfiguredEnvironmentName,
  isInternalTestEnvironment,
} from "../lib/internal-test-environment";

// MED-008: visible only when NEXT_PUBLIC_ENVIRONMENT_NAME=test (see
// app/lib/internal-test-environment.ts) - never shown in a hypothetical
// production build, never blocks the UI, never contains a secret.
export function InternalTestBanner() {
  const environmentName = getConfiguredEnvironmentName();
  if (!isInternalTestEnvironment(environmentName)) {
    return null;
  }
  return (
    <div
      role="status"
      data-testid="internal-test-banner"
      style={{
        background: "#7a1f1f",
        color: "#fff",
        textAlign: "center",
        padding: "0.4rem",
        fontSize: "0.85rem",
        fontWeight: 600,
      }}
    >
      INTERNAL TEST ENVIRONMENT — synthetic data only, no real patients
    </div>
  );
}

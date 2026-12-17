/**
 * The first-run checklist (TEMPA-106, TEMPA-255): what tempa-web shows of `GET /v1/tenant/onboarding`. The progress is
 * tempa-api's, derived from real data; nothing here decides whether a step is done.
 */
import type { Onboarding, OnboardingStep, RoleBinding } from "./api-types";
import { scopesFor } from "./permissions";

/** The tenant's platform owners see the checklist: `tenant.settings` on the tenant node itself. */
export function seesOnboarding(roles: RoleBinding[]): boolean {
  return scopesFor(roles, "tenant.settings").some((path) => !path.includes("."));
}

/** The step to do next: the first that is not done, or null when all are. */
export function nextStep(onboarding: Onboarding): OnboardingStep | null {
  return onboarding.steps.find((step) => !step.done) ?? null;
}

/** How often the open checklist re-reads the page (TEMPA-255), so the first decision shows up live. */
export const REFRESH_SECONDS = 10;

/** Whether the checklist keeps re-reading: while it shows and a step is still to do. */
export function refreshes(onboarding: Onboarding): boolean {
  return !onboarding.dismissed && !onboarding.complete;
}

/** "2 of 6 done", or "All done" when every step is. */
export function progressLabel(onboarding: Onboarding): string {
  return onboarding.complete ? "All done" : `${onboarding.done} of ${onboarding.total} done`;
}

/** Where the install commands come from today, for the note under the harness step. */
export function installPathNote(onboarding: Onboarding): string | null {
  if (onboarding.install_path !== "private-plugin-repos") return null;
  return "Until the public launch, Tempa's plugin repositories on GitHub are private: ask Devleaps for read access for each developer, and use a git credential that needs no prompt (gh auth login, then gh auth setup-git).";
}

import { describe, expect, it } from "vitest";
import type { Onboarding, OnboardingStep, RoleBinding } from "./api-types";
import {
  REFRESH_SECONDS,
  installPathNote,
  nextStep,
  progressLabel,
  refreshes,
  seesOnboarding,
} from "./onboarding";

function step(id: OnboardingStep["id"], done: boolean): OnboardingStep {
  return { id, title: id, done, detail: "" };
}

function onboarding(done: boolean[], over: Partial<Onboarding> = {}): Onboarding {
  const ids: OnboardingStep["id"][] = [
    "install_and_login",
    "first_decision",
    "own_baseline",
    "add_teams",
    "invite_developers",
    "choose_plan",
  ];
  const steps = ids.map((id, i) => step(id, done[i] ?? false));
  const count = steps.filter((s) => s.done).length;
  return {
    tenant: "acme",
    install_path: "private-plugin-repos",
    steps,
    done: count,
    total: steps.length,
    complete: count === steps.length,
    dismissed: false,
    dismissed_at: null,
    dismissed_by: null,
    ...over,
  };
}

const bind = (role: RoleBinding["role"], path: string): RoleBinding => ({
  role,
  path,
  node: path.split(".").at(-1) ?? path,
});

describe("the first-run checklist (TEMPA-106)", () => {
  it("is for the tenant's platform owners only", () => {
    expect(seesOnboarding([bind("platform_owner", "acme")])).toBe(true);
    expect(seesOnboarding([bind("platform_owner", "acme.opco")])).toBe(false);
    expect(seesOnboarding([bind("developer", "acme")])).toBe(false);
    expect(seesOnboarding([])).toBe(false);
  });

  it("points at the first step that is not done", () => {
    expect(nextStep(onboarding([true, false, false, false, false, false]))?.id).toBe("first_decision");
    expect(nextStep(onboarding([false, true, true, true, true, true]))?.id).toBe("install_and_login");
    expect(nextStep(onboarding([true, true, true, true, true, true]))).toBeNull();
  });

  it("counts what tempa-api derived", () => {
    expect(progressLabel(onboarding([true, true, false, false, false, false]))).toBe("2 of 6 done");
    expect(progressLabel(onboarding([true, true, true, true, true, true]))).toBe("All done");
  });

  it("re-reads the page while it shows and a step is still to do (TEMPA-255)", () => {
    expect(refreshes(onboarding([true, false]))).toBe(true);
    expect(refreshes(onboarding([true, true, true, true, true, true]))).toBe(false);
    expect(refreshes(onboarding([true, false], { dismissed: true }))).toBe(false);
    expect(REFRESH_SECONDS).toBeLessThanOrEqual(15);
  });

  it("says the plugin repositories are private until the public launch (TEMPA-116)", () => {
    const note = installPathNote(onboarding([]));
    expect(note).toContain("plugin repositories on GitHub are private");
    expect(note).not.toContain("Devleaps/tempa");
    expect(installPathNote(onboarding([], { install_path: "public" }))).toBeNull();
  });
});

/** A tenant over its plan (TEMPA-075), and the plan that applies, as tempa-api reports them. */
import type { PlanRef, TenantPlan } from "./api-types";

export interface PlanNotices {
  plan: string;
  items: string[];
  /** What being over does: nothing in the soft mode; new invites wait in the hard mode. */
  consequence: string;
}

/** The notices a platform owner sees when the tenant is over its plan (TEMPA-075); null when there are none. */
export function planNotices(status: TenantPlan | null | undefined): PlanNotices | null {
  const notices = status?.notices ?? [];
  if (!status || !notices.length) return null;
  const consequence =
    status.enforcement === "hard"
      ? "New invites wait until the plan changes; developer sessions, guardrails and sync keep working."
      : "Nothing stops: developer sessions, guardrails, sync and invites keep working.";
  return { plan: status.plan.name, items: notices.map((n) => n.message), consequence };
}

/** The plan that applies, for the operator console; "(default)" when nobody put the tenant on a plan. */
export function planRefLabel(ref: PlanRef | null | undefined): string {
  if (!ref) return "—";
  return ref.assigned ? ref.name : `${ref.name} (default)`;
}

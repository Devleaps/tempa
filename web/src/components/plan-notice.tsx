import { TriangleAlert } from "lucide-react";
import Link from "next/link";
import type { TenantPlan } from "@/lib/api-types";
import { planNotices } from "@/lib/plan";

/** For platform owners: the tenant is over its plan (TEMPA-075). A notice, never a block. */
export function PlanNotice({ status, link = true }: { status: TenantPlan | null; link?: boolean }) {
  const notices = planNotices(status);
  if (!notices) return null;
  return (
    <div role="status" className="mb-4 rounded-md border border-warn/40 px-4 py-3 text-sm text-fg">
      <p className="flex items-center gap-2 font-medium">
        <TriangleAlert className="size-4 text-warn" aria-hidden />
        Your tenant is over its {notices.plan} plan
      </p>
      <ul className="mt-1 list-disc pl-6 text-fg-muted">
        {notices.items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
      <p className="mt-1 text-xs text-fg-subtle">
        {notices.consequence} An operator or your partner changes the plan.
        {link ? (
          <>
            {" "}
            <Link href="/settings/plan" className="underline">
              See the plan
            </Link>
          </>
        ) : null}
      </p>
    </div>
  );
}

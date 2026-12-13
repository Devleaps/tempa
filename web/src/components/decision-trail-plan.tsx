import Link from "next/link";
import { Card } from "@/components/ui";

/**
 * The decision trail without the plan (#678): platform owners, who can do something about it, get the API's
 * message and where the plan is; everyone else sees nothing.
 */
export function PlanHint({ detail, owner }: { detail: string; owner: boolean }) {
  if (!owner) return null;
  return (
    <Card title="Decision trail" description="Enterprise plan">
      <p className="text-sm text-fg-muted">
        {detail} Your plan and what it includes are on the{" "}
        <Link href="/settings/plan" className="text-fg underline underline-offset-2">
          Plan page
        </Link>
        .
      </p>
    </Card>
  );
}

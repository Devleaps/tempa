import type { Metadata } from "next";
import { PublicPage } from "@/components/public-shell";
import { SecurityView } from "@/components/trust-view";
import { parseDoc } from "@/lib/docs";
import { readSecurityPolicy } from "@/lib/docs-source";
import { publicAction } from "@/lib/module-slots";
import { contactUrl } from "@/lib/product";

export const metadata: Metadata = {
  title: "Security",
  description:
    "How Tempa keeps each organisation's data apart, protects secrets and the audit log, and how to report a vulnerability.",
};
export const dynamic = "force-dynamic";

/** Security (TEMPA-107): the measures in place, then SECURITY.md as it is. */
export default async function SecurityPage() {
  const [action, policy] = await Promise.all([publicAction(), readSecurityPolicy()]);
  const contact = contactUrl();
  return (
    <PublicPage action={action} current="/security">
      <SecurityView policy={policy === null ? null : parseDoc(policy, 1)} contact={contact} />
    </PublicPage>
  );
}

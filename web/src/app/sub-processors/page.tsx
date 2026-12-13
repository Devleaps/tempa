import type { Metadata } from "next";
import { PublicPage } from "@/components/public-shell";
import { SubProcessorsView } from "@/components/trust-view";
import { publicAction } from "@/lib/module-slots";
import { contactUrl } from "@/lib/product";

export const metadata: Metadata = {
  title: "Sub-processors",
  description: "The companies that process customer data for Tempa, what for and where.",
};
export const dynamic = "force-dynamic";

/** Sub-processors (TEMPA-107), for information; the binding list is in the DPA. */
export default async function SubProcessorsPage() {
  const contact = contactUrl();
  return (
    <PublicPage action={await publicAction()} current="/sub-processors">
      <SubProcessorsView contact={contact} />
    </PublicPage>
  );
}

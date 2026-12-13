import type { Metadata } from "next";
import { PublicPage } from "@/components/public-shell";
import { LegalView } from "@/components/trust-view";
import { publicAction } from "@/lib/module-slots";
import { contactUrl } from "@/lib/product";

export const metadata: Metadata = {
  title: "Legal",
  description: "Tempa's terms of service, privacy policy and data processing agreement.",
};
export const dynamic = "force-dynamic";

/**
 * Legal (TEMPA-107): the status of the terms, the privacy policy and the DPA. Their texts are not published
 * until counsel has reviewed the drafts in docs/legal (TEMPA-128).
 */
export default async function LegalPage() {
  const contact = contactUrl();
  return (
    <PublicPage action={await publicAction()} current="/legal">
      <LegalView contact={contact} />
    </PublicPage>
  );
}

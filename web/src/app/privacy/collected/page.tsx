import type { Metadata } from "next";
import { CollectedView } from "@/components/collected-view";
import { PublicPage } from "@/components/public-shell";
import { COLLECTED_HREF } from "@/lib/collected";
import { publicAction, trustPages } from "@/lib/module-slots";
import { contactUrl } from "@/lib/product";

export const metadata: Metadata = {
  title: "What Tempa collects",
  description:
    "Every field Tempa's telemetry can hold, what is replaced by a code or dropped unless switched on, and how long it is kept.",
};
export const dynamic = "force-dynamic";

/** What Tempa collects (TEMPA-292): public, the same for every organisation, no tenant data. */
export default async function CollectedPage() {
  return (
    <PublicPage action={await publicAction()} current={COLLECTED_HREF}>
      <CollectedView
        contact={contactUrl()}
        related={trustPages().filter((page) => page.href !== COLLECTED_HREF)}
      />
    </PublicPage>
  );
}

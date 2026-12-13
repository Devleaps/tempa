import type { Metadata } from "next";
import { PositioningView } from "@/components/positioning";
import { PublicPage } from "@/components/public-shell";
import { publicAction, whyPages } from "@/lib/module-slots";
import { WHY_HUB } from "@/lib/positioning";

export const metadata: Metadata = { title: WHY_HUB.title, description: WHY_HUB.lead };
export const dynamic = "force-dynamic";

/** Why Tempa (TEMPA-103): one control plane for every coding harness, and the way to the other pages. */
export default async function WhyPage() {
  const action = await publicAction();
  return (
    <PublicPage action={action} current="/why">
      <PositioningView page={WHY_HUB} action={action} pages={whyPages()} />
    </PublicPage>
  );
}

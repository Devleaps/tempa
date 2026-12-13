import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { PositioningView } from "@/components/positioning";
import { PublicPage } from "@/components/public-shell";
import { publicAction } from "@/lib/module-slots";
import { whyPage } from "@/lib/positioning";

export const dynamic = "force-dynamic";

type Props = { params: Promise<{ slug: string }> };

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const page = whyPage((await params).slug);
  return page ? { title: page.title, description: page.lead } : {};
}

/** A positioning page per theme and persona (TEMPA-103); an unknown one is a 404. */
export default async function WhySubPage({ params }: Props) {
  const page = whyPage((await params).slug);
  if (!page) notFound();
  const action = await publicAction();
  return (
    <PublicPage action={action} current="/why">
      <PositioningView page={page} action={action} />
    </PublicPage>
  );
}

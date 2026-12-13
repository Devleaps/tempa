import { randomUUID } from "node:crypto";
import type { Metadata } from "next";
import { ContactContent } from "@/components/contact-form";
import { PublicPage } from "@/components/public-shell";
import { isContactKind, isContactOpen } from "@/lib/contact";
import { publicAction } from "@/lib/module-slots";
import { contactUrl } from "@/lib/product";

export const metadata: Metadata = {
  title: "Contact",
  description: "Ask for a demo of Tempa, an enterprise offer, or ask a question.",
};
export const dynamic = "force-dynamic";

type Props = { searchParams: Promise<{ sent?: string; error?: string; kind?: string }> };

/** Contact and demo requests (TEMPA-109): filed in Bridge through tempa-api; the form hides while that is off. */
export default async function ContactPage({ searchParams }: Props) {
  const query = await searchParams;
  const [action, open] = await Promise.all([publicAction(), isContactOpen()]);
  const contact = contactUrl();
  return (
    <PublicPage action={action} current="/contact">
      <ContactContent
        state={{
          open,
          sent: query.sent === "1",
          error: query.error ?? null,
          kind: isContactKind(query.kind) ? query.kind : "demo",
          requestId: randomUUID(),
          contact,
        }}
      />
    </PublicPage>
  );
}

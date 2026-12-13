import type { Metadata } from "next";
import { DocsIndex, DocsNav } from "@/components/docs-view";
import { PublicPage } from "@/components/public-shell";
import { publicAction } from "@/lib/module-slots";

export const metadata: Metadata = {
  title: "Documentation",
  description: "Install Tempa, write its config and policies, and connect MCP: the public documentation.",
};
export const dynamic = "force-dynamic";

/** The public docs' start page (TEMPA-104). */
export default async function DocsPage() {
  const action = await publicAction();
  return (
    <PublicPage action={action} current="/docs">
      <div className="mx-auto grid w-full max-w-6xl grid-cols-1 gap-10 px-4 py-10 md:grid-cols-[13rem_minmax(0,1fr)]">
        <DocsNav />
        <DocsIndex />
      </div>
    </PublicPage>
  );
}

import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { DraftEditor } from "@/components/drafts-view";
import { NoAccess } from "@/components/no-access";
import { QueryProvider } from "@/components/query-provider";
import { SubNav } from "@/components/sub-nav";
import { PageHeader } from "@/components/ui";
import { parseDraftLink } from "@/lib/add-node";
import { EDIT_CONFIG_HREF } from "@/lib/config-home";
import { CONFIG_TABS } from "@/lib/config-pages";
import { canOnTenant } from "@/lib/drafts";
import { hasPermission, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Config draft" };

type Params = {
  params: Promise<{ id: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
};

/**
 * One config draft (TEMPA-084): files, editor, issues, diff, preview, publish. `?tab=tree&add=<node>&kind=team`
 * opens the add panel (the Tree page's "Add a team").
 */
export default async function DraftPage({ params, searchParams }: Params) {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "config.read")) {
    return <NoAccess section="Config drafts" roles={rolesWith("config.read")} />;
  }
  const id = decodeURIComponent((await params).id);
  const link = parseDraftLink(await searchParams);
  const [draft, nodes] = await Promise.all([load((api) => api.draft(id)), load((api) => api.nodes())]);
  return (
    <>
      <PageHeader
        eyebrow="Config draft"
        title={"error" in draft ? "Draft" : draft.data.title}
        description={
          <Link href={EDIT_CONFIG_HREF} className="underline">
            All drafts
          </Link>
        }
      />
      <SubNav label="Config" links={CONFIG_TABS} current="/config/drafts" />
      {"error" in draft ? (
        <ApiErrorState error={draft.error} what="the draft" />
      ) : (
        <QueryProvider>
          <DraftEditor
            initial={draft.data}
            canEdit={canOnTenant(me.roles, "config.edit")}
            canEditContent={canOnTenant(me.roles, "config.edit_content")}
            canPublish={canOnTenant(me.roles, "config.publish")}
            viewer={{ email: me.email, roles: me.roles }}
            link={link}
            nodes={"error" in nodes ? [] : nodes.data.nodes}
          />
        </QueryProvider>
      )}
    </>
  );
}

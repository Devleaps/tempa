import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { HowThisWorks } from "@/components/how-this-works";
import { LibraryView } from "@/components/library-view";
import { NoAccess } from "@/components/no-access";
import { QueryProvider } from "@/components/query-provider";
import { SubscriptionsView } from "@/components/subscriptions-view";
import { Card, PageHeader, secondaryButtonClass } from "@/components/ui";
import { configIntro, configViewer } from "@/lib/config-pages";
import { hasPermission, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Library" };

/**
 * The starter library (TEMPA-121): the packs the tenant may see (the installation's, its partner's, its own),
 * their versions and files, and adding one to a node through a draft; and the one place the tenant's pack
 * subscriptions (TEMPA-118) are managed. Reading packs needs no role; the subscriptions beside them need
 * config.read, and subscribing config.edit on the tenant node (as the API).
 */
export default async function LibraryPage() {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "config.read")) {
    return <NoAccess section="Library" roles={rolesWith("config.read")} />;
  }
  const [packs, subscriptions, nodes, drafts] = await Promise.all([
    load((api) => api.libraryPacks()),
    load((api) => api.subscriptions()),
    load((api) => api.nodes()),
    load((api) => api.drafts()),
  ]);
  const viewer = configViewer(me.roles, "data" in drafts ? drafts.data.mode : null);
  const canEdit = viewer.canEdit;
  const nodeOptions = "data" in nodes ? nodes.data.nodes : [];

  return (
    <>
      <PageHeader
        eyebrow="Standards and skills"
        title="Library"
        description="Curated packs of standards, skills, commands, agents, policy bundles and MCP templates. Look inside a pack, then add it to a node."
        actions={
          <a href="#subscriptions" className={secondaryButtonClass}>
            Subscriptions
          </a>
        }
      />
      <HowThisWorks id="library" intro={configIntro("library", viewer)} />
      {"error" in packs ? (
        <ApiErrorState error={packs.error} what="the library" />
      ) : "error" in subscriptions ? (
        <ApiErrorState error={subscriptions.error} what="the pack subscriptions" />
      ) : (
        // One provider: the cards' subscribed badges and the subscriptions table share their query.
        <QueryProvider>
          <LibraryView
            initialPacks={packs.data}
            initialSubscriptions={subscriptions.data}
            nodes={canEdit ? nodeOptions : []}
            tenant={me.tenant}
            canEdit={canEdit}
          />
          <Card
            id="subscriptions"
            title="Subscriptions"
            description="The packs your config subscribes to, pinned to a version; a newer version comes in as a draft to review"
            className="mt-6"
          >
            <SubscriptionsView
              initial={subscriptions.data}
              packs={packs.data.packs}
              nodes={nodeOptions}
              canEdit={canEdit}
            />
          </Card>
        </QueryProvider>
      )}
    </>
  );
}

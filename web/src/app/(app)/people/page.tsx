import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { JoinRequestsView } from "@/components/join-requests-view";
import { NoAccess } from "@/components/no-access";
import { NodePicker } from "@/components/node-picker";
import { PeopleView } from "@/components/people-view";
import { QueryProvider } from "@/components/query-provider";
import { Card, EmptyState, Mono, PageHeader, buttonClass, labelClass } from "@/components/ui";
import { slotComponents } from "@/lib/module-slots";
import { hasPermission, nodesWith, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "People" };

/**
 * People per node (TEMPA-064): who has which role, invites, and roles managed in Tempa; above them the cards
 * modules add (their `people` slot).
 */
export default async function PeoplePage({ searchParams }: { searchParams: Promise<{ node?: string }> }) {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "member.read")) {
    return <NoAccess section="People" roles={rolesWith("member.read")} />;
  }
  const nodes = await load((api) => api.nodes());
  if ("error" in nodes) {
    return (
      <>
        <PageHeader eyebrow="People" title="People" />
        <ApiErrorState error={nodes.error} what="the tree" />
      </>
    );
  }
  const options = nodesWith(nodes.data.nodes, me.roles, "member.read");
  const wanted = (await searchParams).node;
  const selected =
    options.find((n) => n.id === wanted) ?? options.find((n) => n.id === me.default_node) ?? options[0];
  const [members, joinRequests] = await Promise.all([
    selected ? load((api) => api.members(selected.id)) : null,
    // Requests to join through a verified domain (TEMPA-065), for whoever may hand out roles somewhere.
    hasPermission(me.roles, "member.write") ? load((api) => api.joinRequests()) : null,
  ]);

  return (
    <>
      <PageHeader
        eyebrow="People"
        title={selected ? `People on ${selected.name}` : "People"}
        description="Roles come from Entra groups in the config repo, or are granted in Tempa: directly, or by an invite the person accepts. Roles on a node apply to everything below it."
      />

      <Card title="Node" className="mb-4">
        <form action="/people" className="flex flex-col gap-3 sm:flex-row sm:items-end">
          <div className="min-w-0 flex-1">
            <label htmlFor="people-node" className={labelClass}>
              Node
            </label>
            <NodePicker id="people-node" name="node" nodes={options} defaultValue={selected?.id} />
          </div>
          <button type="submit" className={buttonClass}>
            Show
          </button>
        </form>
        {selected ? (
          <p className="mt-3 text-xs text-fg-muted">
            <Mono>{selected.path}</Mono>
          </p>
        ) : null}
      </Card>

      {slotComponents("people").map((Slot, i) => (
        <Slot key={i} me={me} />
      ))}

      <QueryProvider>
        {joinRequests && "error" in joinRequests ? (
          <ApiErrorState error={joinRequests.error} what="the join requests" />
        ) : joinRequests ? (
          <JoinRequestsView initial={joinRequests.data} />
        ) : null}
        {!selected ? (
          <EmptyState title="No nodes in your scope" />
        ) : members && "error" in members ? (
          <ApiErrorState error={members.error} what={`the people on ${selected.id}`} />
        ) : members ? (
          <PeopleView key={selected.id} node={selected.id} nodeName={selected.name} initial={members.data} />
        ) : null}
      </QueryProvider>
    </>
  );
}

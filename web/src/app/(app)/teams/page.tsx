import { ChevronRight, FolderGit2, Search } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import { AddTeamButton } from "@/components/add-team-button";
import { ApiErrorState } from "@/components/api-error";
import { ConfigHomeNote, NoConfigYet } from "@/components/config-home";
import { NoAccess } from "@/components/no-access";
import {
  Badge,
  Card,
  EmptyState,
  ExternalLink,
  Mono,
  PageHeader,
  inputClass,
  secondaryButtonClass,
} from "@/components/ui";
import { canHoldTeam } from "@/lib/add-node";
import { configHome, configNodeUrl, type ConfigHome } from "@/lib/config-home";
import { canOnTenant } from "@/lib/drafts";
import { configRepo } from "@/lib/env";
import { hasPermission, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import type { RoleBinding, TreeNode } from "@/lib/api-types";
import {
  KIND_LABELS,
  buildTree,
  countTree,
  countsText,
  filterTree,
  nodePageLinks,
  type TreeBranch,
} from "@/lib/tree";

export const metadata: Metadata = { title: "Teams and repos" };

interface BranchProps {
  branch: TreeBranch;
  canProfile: boolean;
  /** May the viewer edit the config: then "Add a team" under the nodes that may hold one. */
  canEdit: boolean;
  home: ConfigHome;
  roles: RoleBinding[];
  depth: number;
}

/** People, devices and the enrolled share in the node's subtree (counted by tempa-api), and where to see them. */
function NodeFacts({ node, roles }: { node: TreeNode; roles: RoleBinding[] }) {
  const links = nodePageLinks(node, roles);
  if (!node.counts && !links.length) return null;
  return (
    <span className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-fg-muted">
      {node.counts ? (
        <span title="Everyone whose default team is this node or one below it">
          {countsText(node.counts)}
        </span>
      ) : null}
      {links.map((l) => (
        <Link key={l.label} href={l.href} className="hover:text-fg hover:underline">
          {l.label}
          <span className="sr-only"> of {node.name}</span>
        </Link>
      ))}
    </span>
  );
}

function Branch({ branch, canProfile, canEdit, home, roles, depth }: BranchProps) {
  const { node, children } = branch;
  const fileHref = configNodeUrl(home, node);
  const body = (
    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1">
      <Badge>{KIND_LABELS[node.kind] ?? node.kind}</Badge>
      {canProfile ? (
        <Link href={`/teams/${encodeURIComponent(node.id)}`} className="font-medium text-fg hover:underline">
          {node.name}
        </Link>
      ) : (
        <span className="font-medium text-fg">{node.name}</span>
      )}
      <Mono className="text-fg-subtle">{node.id}</Mono>
      {node.repos.length ? (
        <span className="text-xs text-fg-muted">
          {node.repos.length} repo{node.repos.length === 1 ? "" : "s"}
        </span>
      ) : null}
      <NodeFacts node={node} roles={roles} />
      <span className="ml-auto flex items-center gap-3">
        {canProfile ? (
          <Link
            href={`/teams/${encodeURIComponent(node.id)}`}
            className="text-xs text-fg-muted hover:text-fg hover:underline"
          >
            Effective profile
          </Link>
        ) : null}
        {canEdit && canHoldTeam(node.kind) ? <AddTeamButton parent={node.id} name={node.name} /> : null}
        {fileHref ? (
          <ExternalLink href={fileHref} className="text-xs">
            {node.source ? "node file" : "find in config repo"}
          </ExternalLink>
        ) : null}
      </span>
    </div>
  );
  const repos = node.repos.length ? (
    <ul className="mb-1 ml-7 mt-1 flex flex-col gap-1" aria-label={`Repos of ${node.name}`}>
      {node.repos.map((r) => (
        <li key={r} className="flex items-center gap-2 text-xs text-fg-muted">
          <FolderGit2 className="size-3.5 shrink-0" aria-hidden strokeWidth={1.5} />
          <Mono>{r}</Mono>
        </li>
      ))}
    </ul>
  ) : null;

  if (!children.length) {
    return (
      <li className="py-1.5">
        <div className="flex items-start gap-2">
          <span className="size-5 shrink-0" aria-hidden />
          {body}
        </div>
        {repos}
      </li>
    );
  }
  return (
    <li className="py-1.5">
      <details open={depth < 4}>
        <summary className="flex items-start gap-2 rounded-md">
          <ChevronRight
            className="tempa-chevron mt-0.5 size-5 shrink-0 text-fg-subtle transition-transform"
            aria-hidden
          />
          <span className="sr-only">Show or hide the nodes under {node.name}</span>
          {body}
        </summary>
        {repos}
        <ul className="ml-2.5 border-l border-line pl-4">
          {children.map((c) => (
            <Branch
              key={c.node.id}
              branch={c}
              canProfile={canProfile}
              canEdit={canEdit}
              home={home}
              roles={roles}
              depth={depth + 1}
            />
          ))}
        </ul>
      </details>
    </li>
  );
}

export default async function TreePage({ searchParams }: { searchParams: Promise<{ q?: string }> }) {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "tree.read")) {
    return <NoAccess section="The tree" roles={rolesWith("tree.read")} />;
  }
  const { q = "" } = await searchParams;
  const [result, listing] = await Promise.all([
    load((api) => api.nodes({ counts: true })),
    // The config's home (managed, its own repo, or the installation's) and whether a version is live.
    hasPermission(me.roles, "config.read") ? load((api) => api.drafts()) : null,
  ]);
  const drafts = listing && "data" in listing ? listing.data : null;
  const home = configHome(drafts, configRepo());
  const canEdit = canOnTenant(me.roles, "config.edit");
  const header = (
    <PageHeader
      eyebrow="Teams and repos"
      title="The tree"
      description={
        <>
          Your part of the tenant: opcos, departments, teams and projects, and the repos that map to them.
          Open a node to see the effective profile a developer there gets, and why.{" "}
          <ConfigHomeNote home={home} canEdit={canEdit} />
        </>
      }
    />
  );
  if ("error" in result) {
    return (
      <>
        {header}
        <ApiErrorState error={result.error} what="the tree" />
      </>
    );
  }
  const tree = buildTree(result.data.nodes);
  const shown = filterTree(tree, q);
  const totals = countTree(tree);
  const canProfile = hasPermission(me.roles, "profile.read");

  return (
    <>
      {header}
      {drafts && drafts.live === null ? (
        <div className="mb-4">
          <NoConfigYet canEdit={canEdit} />
        </div>
      ) : null}
      <Card
        title={`${totals.nodes} nodes, ${totals.repos} repos`}
        description={`Scope: ${result.data.scopes.join(", ") || "none"}`}
        actions={
          <form role="search" className="flex items-center gap-2" action="/teams">
            <label htmlFor="tree-q" className="sr-only">
              Filter nodes and repos
            </label>
            <input
              id="tree-q"
              name="q"
              defaultValue={q}
              placeholder="Filter by node or repo"
              className={`${inputClass} w-56`}
            />
            <button type="submit" className={secondaryButtonClass} aria-label="Filter">
              <Search className="size-4" aria-hidden strokeWidth={1.5} />
            </button>
          </form>
        }
      >
        {shown.length ? (
          <ul aria-label="Nodes">
            {shown.map((b) => (
              <Branch
                key={b.node.id}
                branch={b}
                canProfile={canProfile}
                canEdit={canEdit}
                home={home}
                roles={me.roles}
                depth={0}
              />
            ))}
          </ul>
        ) : (
          <EmptyState title={q ? `Nothing matches “${q}”` : "No nodes"}>
            {q ? (
              <Link href="/teams" className="underline">
                Clear the filter
              </Link>
            ) : (
              "Nodes show here once a config version is published."
            )}
          </EmptyState>
        )}
      </Card>
    </>
  );
}

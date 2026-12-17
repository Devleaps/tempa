import type { NodeCounts, RoleBinding, TreeNode } from "./api-types";
import { formatPercent } from "./format";
import { canOnPath, type Permission } from "./permissions";

export interface TreeBranch {
  node: TreeNode;
  children: TreeBranch[];
}

const KIND_ORDER: Record<string, number> = { tenant: 0, opco: 1, dept: 2, team: 3, project: 4 };

/**
 * Nest the flat `/v1/nodes` list. Roots are the nodes whose parent the viewer cannot see (their scopes), so a
 * team lead's tree starts at their team. Children sort by kind, then name.
 */
export function buildTree(nodes: TreeNode[]): TreeBranch[] {
  const byId = new Map<string, TreeBranch>();
  for (const node of nodes) byId.set(node.id, { node, children: [] });
  const roots: TreeBranch[] = [];
  for (const branch of byId.values()) {
    const parent = branch.node.parent ? byId.get(branch.node.parent) : undefined;
    if (parent) parent.children.push(branch);
    else roots.push(branch);
  }
  const sort = (list: TreeBranch[]) => {
    list.sort(
      (a, b) =>
        (KIND_ORDER[a.node.kind] ?? 9) - (KIND_ORDER[b.node.kind] ?? 9) ||
        a.node.name.localeCompare(b.node.name),
    );
    list.forEach((b) => sort(b.children));
  };
  sort(roots);
  return roots;
}

export function countTree(branches: TreeBranch[]): { nodes: number; repos: number } {
  let nodes = 0;
  let repos = 0;
  const walk = (list: TreeBranch[]) => {
    for (const b of list) {
      nodes += 1;
      repos += b.node.repos.length;
      walk(b.children);
    }
  };
  walk(branches);
  return { nodes, repos };
}

/** Keep the branches whose node (or a descendant) matches the text, with their ancestors. */
export function filterTree(branches: TreeBranch[], text: string): TreeBranch[] {
  const q = text.trim().toLowerCase();
  if (!q) return branches;
  const matches = (n: TreeNode) =>
    n.id.toLowerCase().includes(q) ||
    n.name.toLowerCase().includes(q) ||
    n.repos.some((r) => r.toLowerCase().includes(q));
  const out: TreeBranch[] = [];
  for (const b of branches) {
    if (matches(b.node)) {
      out.push(b);
      continue;
    }
    const children = filterTree(b.children, q);
    if (children.length) out.push({ node: b.node, children });
  }
  return out;
}

export const KIND_LABELS: Record<string, string> = {
  tenant: "Tenant",
  opco: "Opco",
  dept: "Department",
  team: "Team",
  project: "Project",
};

/** A node row's links to the pages filtered to it, each only where the viewer may open that page there. */
export function nodePageLinks(
  node: Pick<TreeNode, "id" | "path">,
  roles: RoleBinding[],
): { label: string; href: string }[] {
  const q = `?node=${encodeURIComponent(node.id)}`;
  const pages: { label: string; href: string; permission: Permission }[] = [
    { label: "People", href: `/people${q}`, permission: "member.read" },
    { label: "Devices", href: `/devices${q}`, permission: "device.read" },
    { label: "Insights", href: `/insights${q}`, permission: "kpi.read" },
  ];
  return pages
    .filter((p) => canOnPath(roles, p.permission, node.path))
    .map(({ label, href }) => ({ label, href }));
}

/** A node's counts in a few words: "4 people · 5 devices · 75% enrolled". */
export function countsText(counts: NodeCounts): string {
  return [
    counts.people === 1 ? "1 person" : `${counts.people} people`,
    counts.devices === 1 ? "1 device" : `${counts.devices} devices`,
    `${formatPercent(counts.enrolment_rate)} enrolled`,
  ].join(" · ");
}

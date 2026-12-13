/**
 * The node picker's pure part: the nodes in tree order with their depth, the type-ahead filter and what a
 * key does in the open list. The component is `components/node-picker.tsx`.
 */

/**
 * A node to choose. Both the live tree (`TreeNode`, a dotted `path`) and a draft's tree (`DraftTreeNode`, a
 * `path` of ids) fit. `parent` is used when given; otherwise the path says it.
 */
export interface PickerNode {
  id: string;
  name: string;
  kind: string;
  path: string | readonly string[];
  parent?: string | null;
}

export interface PickerRow {
  node: PickerNode;
  /** Nesting below the top-most node in the list: 0 for a root. */
  depth: number;
}

const KIND_ORDER: Record<string, number> = { tenant: 0, opco: 1, dept: 2, team: 3, project: 4 };

function segments(path: PickerNode["path"]): readonly string[] {
  return typeof path === "string" ? path.split(".") : path;
}

/** Whether the node is `scope` itself or below it. */
export function isUnder(node: PickerNode, scope: string): boolean {
  return segments(node.path).includes(scope);
}

/**
 * The nodes in tree order (a parent before its children; siblings by kind, then name), each with its depth.
 * A node whose parent is not in the list hangs under its nearest ancestor that is, or becomes a root: a
 * filtered list (the nodes in your scope, the nodes without a setting) still reads as a tree.
 */
export function pickerRows(nodes: readonly PickerNode[], scope?: string): PickerRow[] {
  const list = scope ? nodes.filter((n) => isUnder(n, scope)) : [...nodes];
  const ids = new Set(list.map((n) => n.id));
  const children = new Map<string | null, PickerNode[]>();
  for (const node of list) {
    const up = node.parent !== undefined ? [node.parent ?? ""] : [];
    const ancestors = [...up, ...segments(node.path).slice(0, -1).reverse()];
    const parent = ancestors.find((a) => a !== node.id && ids.has(a)) ?? null;
    children.set(parent, [...(children.get(parent) ?? []), node]);
  }
  const rows: PickerRow[] = [];
  const walk = (parent: string | null, depth: number) => {
    const level = [...(children.get(parent) ?? [])].sort(
      (a, b) => (KIND_ORDER[a.kind] ?? 9) - (KIND_ORDER[b.kind] ?? 9) || a.name.localeCompare(b.name),
    );
    for (const node of level) {
      rows.push({ node, depth });
      walk(node.id, depth + 1);
    }
  };
  walk(null, 0);
  return rows;
}

/** Whether the typed text matches the node: its name or id, any case. */
export function matchesNode(node: PickerNode, text: string): boolean {
  const q = text.trim().toLowerCase();
  return !q || node.name.toLowerCase().includes(q) || node.id.toLowerCase().includes(q);
}

/**
 * The rows for the typed text: the matches with their ancestors, so a match keeps its place in the tree.
 * Rows are in tree order, so a row's ancestors are the nearest earlier rows of smaller depth.
 */
export function filterRows(rows: readonly PickerRow[], text: string): PickerRow[] {
  if (!text.trim()) return [...rows];
  const keep = new Set<number>();
  rows.forEach((row, i) => {
    if (!matchesNode(row.node, text)) return;
    keep.add(i);
    let depth = row.depth;
    for (let j = i - 1; j >= 0 && depth > 0; j--) {
      if (rows[j]!.depth < depth) {
        keep.add(j);
        depth = rows[j]!.depth;
      }
    }
  });
  return rows.filter((_, i) => keep.has(i));
}

/** Where the highlight goes as you type: the first row that matches itself, not one of its ancestors. */
export function firstMatch(rows: readonly PickerRow[], text: string): number {
  return Math.max(
    rows.findIndex((row) => matchesNode(row.node, text)),
    0,
  );
}

export type PickerKeyAction =
  { open: true; move: number } | { move: number } | { choose: true } | { close: true } | null;

/**
 * What a key does in the picker's text field. Closed: the arrows open the list. Open: the arrows move
 * (wrapping), Home and End jump, Enter chooses, Escape and Tab close. Typing is left to the field.
 */
export function pickerKey(key: string, open: boolean, active: number, count: number): PickerKeyAction {
  if (!open) {
    if (key === "ArrowDown") return { open: true, move: Math.max(active, 0) };
    if (key === "ArrowUp") return { open: true, move: active >= 0 ? active : count - 1 };
    return null;
  }
  if (key === "Escape" || key === "Tab") return { close: true };
  if (!count) return null;
  switch (key) {
    case "ArrowDown":
      return { move: (active + 1) % count };
    case "ArrowUp":
      return { move: active <= 0 ? count - 1 : active - 1 };
    case "Home":
      return { move: 0 };
    case "End":
      return { move: count - 1 };
    case "Enter":
      return active >= 0 ? { choose: true } : null;
    default:
      return null;
  }
}

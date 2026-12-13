import { Building, Building2, ChevronDown, ChevronRight, FolderGit2, Network, Users } from "lucide-react";
import type { ReactNode } from "react";
import type { ConfigIssue, NodeKindName, RawSetting, SettingSpec } from "@/lib/api-types";
import { issueText } from "@/lib/drafts";
import { KIND_LABELS } from "@/lib/tree";
import {
  constraint,
  issueCount,
  settingSummary,
  whyText,
  type Effective,
  type Level,
  type TreeItem,
} from "@/lib/tree-editor";
import { Badge, Mono, cn } from "./ui";

const KIND_ICONS: Record<NodeKindName, typeof Building2> = {
  tenant: Building2,
  opco: Building,
  dept: Network,
  team: Users,
  project: FolderGit2,
};

export function KindIcon({ kind }: { kind: NodeKindName }) {
  const Icon = KIND_ICONS[kind] ?? Building;
  return <Icon className="size-4 shrink-0 text-fg-muted" aria-hidden strokeWidth={1.75} />;
}

/**
 * The draft's tree: one row per node with its kind, name, id, repos and issues; a branch expands and
 * collapses, and the row's button opens the node's dialog.
 */
export function TreeRows({
  items,
  expanded,
  onToggle,
  onOpen,
}: {
  items: TreeItem[];
  expanded: ReadonlySet<string>;
  onToggle: (id: string) => void;
  onOpen: (id: string) => void;
}) {
  return (
    <ul className="flex flex-col">
      {items.map((item) => {
        const { node } = item;
        const open = expanded.has(node.id);
        const { errors, warnings } = issueCount(node);
        return (
          <li key={node.id}>
            <div
              className="flex min-w-0 items-center gap-1.5 rounded py-1 pr-1 hover:bg-bg-inset"
              style={{ paddingLeft: `${item.depth * 1.25}rem` }}
            >
              {item.children.length ? (
                <button
                  type="button"
                  onClick={() => onToggle(node.id)}
                  aria-expanded={open}
                  aria-label={`${open ? "Collapse" : "Expand"} ${node.name}`}
                  className="rounded p-0.5 text-fg-muted hover:text-fg"
                >
                  {open ? (
                    <ChevronDown className="size-4" aria-hidden />
                  ) : (
                    <ChevronRight className="size-4" aria-hidden />
                  )}
                </button>
              ) : (
                <span className="inline-block size-5 shrink-0" aria-hidden />
              )}
              <KindIcon kind={node.kind} />
              <button
                type="button"
                onClick={() => onOpen(node.id)}
                aria-label={`Details of ${KIND_LABELS[node.kind] ?? node.kind} ${node.name} (${node.id})`}
                className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2 text-left"
              >
                <span className="truncate font-medium hover:underline">{node.name}</span>
                <Mono className="text-fg-subtle">{node.id}</Mono>
                <span className="text-xs text-fg-subtle">{KIND_LABELS[node.kind] ?? node.kind}</span>
                {node.repos.length ? (
                  <span className="text-xs text-fg-subtle">
                    {node.repos.length} repo{node.repos.length === 1 ? "" : "s"}
                  </span>
                ) : null}
              </button>
              {errors ? <Badge tone="err">{errors} errors</Badge> : null}
              {warnings ? <Badge tone="warn">{warnings} warnings</Badge> : null}
            </div>
            {item.children.length && open ? (
              <TreeRows items={item.children} expanded={expanded} onToggle={onToggle} onOpen={onOpen} />
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

export function IssueList({ issues }: { issues: ConfigIssue[] }) {
  if (!issues.length) return null;
  return (
    <ul className="flex flex-col gap-1" aria-label="Issues">
      {issues.map((issue, i) => (
        <li key={i} className={cn("font-mono text-xs", issue.level === "warning" ? "text-warn" : "text-err")}>
          {issueText(issue)}
        </li>
      ))}
    </ul>
  );
}

/**
 * One setting on a node: what the node's own file sets, what the levels above set and what that lets this
 * node do, and (with a preview of the draft) the effective value with where each part comes from.
 */
export function SettingRow({
  spec,
  setting,
  levels,
  effective,
  actions,
}: {
  spec: SettingSpec;
  setting: RawSetting | undefined;
  levels: Level[];
  effective: Effective | null;
  actions?: ReactNode;
}) {
  const rule = constraint(spec, levels);
  return (
    <div className="flex flex-col gap-1 border-b border-line py-2 last:border-b-0">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="min-w-0">
          <span className="font-medium">{spec.label}</span> <Mono className="text-fg-subtle">{spec.key}</Mono>
        </div>
        {actions ? <div className="flex gap-2">{actions}</div> : null}
      </div>
      <p className="text-xs text-fg-muted">
        Here:{" "}
        {setting ? <Mono className="text-fg">{settingSummary(spec, setting)}</Mono> : "not set on this node"}
      </p>
      {levels.length ? (
        <p className="text-xs text-fg-muted">
          Above:{" "}
          {levels.map((level, i) => (
            <span key={level.node}>
              {i ? "; " : null}
              <Mono>{level.node}</Mono> {settingSummary(spec, level.setting)}
            </span>
          ))}
        </p>
      ) : null}
      {rule ? (
        <p className="text-xs text-fg-muted">
          {rule.mode === "locked" ? "Locked" : rule.mode === "extendable" ? "Extendable" : "Open"} at{" "}
          <Mono>{rule.node}</Mono>: this node may {rule.help}.
        </p>
      ) : null}
      {effective ? (
        <p className="text-xs">
          <span className="text-fg-muted">With the draft: </span>
          <Mono>{effective.text}</Mono>
          {effective.why.length ? (
            <span className="text-fg-subtle">
              {" "}
              (
              {effective.why
                .map((w) => (effective.why.length > 1 ? `${w.label} ${whyText(w.why)}` : whyText(w.why)))
                .join("; ")}
              )
            </span>
          ) : null}
        </p>
      ) : null}
    </div>
  );
}

import { ChevronRight, GitCommitHorizontal, Lock, LockOpen, Plus } from "lucide-react";
import Link from "next/link";
import type { Why } from "@/generated";
import type { ItemChain } from "@/lib/api-types";
import { cn } from "./ui";
import {
  CHAIN_ACTIONS,
  describeStep,
  describeWhy,
  isInherited,
  modeInfo,
  nodeIdOf,
  shortSha,
} from "@/lib/why";

/** A level of the path: linked to its node page when the viewer may open it, "this node" for the one viewed. */
export function LevelLink({
  path,
  nodePath,
  linkableNodes,
}: {
  path: string;
  nodePath: string;
  linkableNodes: ReadonlySet<string>;
}) {
  const id = nodeIdOf(path);
  if (!isInherited({ node: path }, nodePath)) return <span className="font-mono text-fg">this node</span>;
  if (!linkableNodes.has(id)) return <span className="font-mono text-fg">{id}</span>;
  return (
    <Link
      href={`/teams/${encodeURIComponent(id)}`}
      className="font-mono text-fg underline-offset-2 hover:underline"
    >
      {id}
    </Link>
  );
}

/**
 * Every level on the path that touched an item, top down: who added, removed, overrode or locked it, with
 * the mode each level set. Collapsed; the summary says how many levels.
 */
export function WhyChain({
  name,
  chain,
  nodePath,
  linkableNodes,
}: {
  name: string;
  chain: ItemChain;
  nodePath: string;
  linkableNodes: ReadonlySet<string>;
}) {
  if (!chain.steps.length) return null;
  const levels = chain.steps.length;
  return (
    <details className="mt-1.5 text-xs">
      <summary className="inline-flex items-center gap-1 text-fg-muted hover:text-fg">
        <ChevronRight className="tempa-chevron size-3.5 transition-transform" aria-hidden />
        How it got here
        <span className="sr-only"> for {name}</span>
        <span className="text-fg-subtle">
          · {levels} step{levels === 1 ? "" : "s"}
        </span>
      </summary>
      <ol className="mt-1.5 flex flex-col gap-1 border-l border-line pl-3" aria-label={`Chain of ${name}`}>
        {chain.steps.map((step, i) => (
          <li
            key={`${step.node}-${i}`}
            className={cn(
              "flex flex-wrap items-center gap-x-2 gap-y-1",
              step.action === "refused" || step.action === "kept" ? "text-fg-subtle" : "text-fg-muted",
            )}
            title={describeStep(step)}
          >
            <span className={step.action === "removed" ? "font-medium text-fg" : undefined}>
              {CHAIN_ACTIONS[step.action] ?? step.action}
            </span>
            <span className="text-fg-subtle">at</span>
            <LevelLink path={step.node} nodePath={nodePath} linkableNodes={linkableNodes} />
            <ModeBadge mode={step.mode} />
          </li>
        ))}
      </ol>
    </details>
  );
}

const MODE_STYLE: Record<string, { icon: typeof Lock; className: string }> = {
  locked: { icon: Lock, className: "border-fg bg-fg text-bg" },
  extendable: { icon: Plus, className: "border-line-strong bg-bg-elev text-fg" },
  open: { icon: LockOpen, className: "border-dashed border-line-strong bg-transparent text-fg-muted" },
};

/** Mode as icon + label (never colour alone), with what it means as the tooltip. */
export function ModeBadge({ mode }: { mode: string }) {
  const info = modeInfo(mode);
  const style = MODE_STYLE[mode] ?? MODE_STYLE.open!;
  const Icon = style.icon;
  return (
    <span
      title={info.description}
      className={cn(
        "inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-medium leading-4",
        style.className,
      )}
    >
      <Icon className="size-3" aria-hidden strokeWidth={2} />
      <span className="sr-only">mode </span>
      {info.label}
    </span>
  );
}

/**
 * The why of one item: the node that set it (linked to that node's profile when the viewer may open it),
 * its mode and the config version.
 */
export function WhyLine({
  why,
  nodePath,
  linkableNodes,
}: {
  why: Why;
  /** The node being viewed, to say "this node" rather than repeat its id. */
  nodePath: string;
  /** Node ids the viewer may open. */
  linkableNodes: ReadonlySet<string>;
}) {
  return (
    <span
      className="inline-flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-fg-muted"
      title={describeWhy(why)}
    >
      <span className="inline-flex items-center gap-1">
        <span className="text-fg-subtle">set at</span>
        <LevelLink path={why.node} nodePath={nodePath} linkableNodes={linkableNodes} />
      </span>
      <ModeBadge mode={why.mode} />
      <span className="inline-flex items-center gap-0.5 font-mono">
        <GitCommitHorizontal className="size-3.5" aria-hidden strokeWidth={1.5} />
        <span className="sr-only">config version </span>
        {shortSha(why.version)}
      </span>
    </span>
  );
}

import { ChevronRight } from "lucide-react";
import type { Telemetry } from "@/generated";
import type { EffectiveCoverage, RuleSources } from "@/lib/api-types";
import { itemCoverage } from "@/lib/coverage";
import { configFileUrl, type ConfigHome } from "@/lib/config-home";
import {
  formatSettingValue,
  ruleSource,
  type ProfileItem,
  type ProfileSection,
  type RemovedItem,
} from "@/lib/why";
import { CoverageLine } from "./coverage";
import { Badge, Card, EmptyState, ExternalLink, Mono } from "./ui";
import { LevelLink, WhyChain, WhyLine } from "./why";

function Content({ item }: { item: ProfileItem }) {
  const files = item.asset?.files ? Object.entries(item.asset.files) : [];
  if (!item.asset) return null;
  return (
    <details className="mt-2 rounded-md border border-line bg-bg">
      <summary className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-fg-muted hover:text-fg">
        <ChevronRight className="tempa-chevron size-3.5 transition-transform" aria-hidden />
        Show content
        <span className="sr-only"> of {item.name}</span>
        {files.length ? <span className="text-fg-subtle">· {files.length + 1} files</span> : null}
      </summary>
      <div className="border-t border-line px-3 py-3">
        <pre className="tempa-pre max-h-[28rem] overflow-auto text-fg">{item.asset.content}</pre>
        {files.map(([path, body]) => (
          <div key={path} className="mt-4">
            <p className="mb-1 font-mono text-xs text-fg-muted">{path}</p>
            <pre className="tempa-pre max-h-80 overflow-auto rounded-md border border-line bg-bg-elev p-3 text-fg">
              {body}
            </pre>
          </div>
        ))}
        <p className="mt-3 font-mono text-[11px] text-fg-subtle">{item.asset.content_hash}</p>
      </div>
    </details>
  );
}

function Item({
  item,
  section,
  nodePath,
  linkable,
  home,
  coverage,
}: {
  item: ProfileItem;
  section: string;
  nodePath: string;
  linkable: ReadonlySet<string>;
  home: ConfigHome;
  coverage?: EffectiveCoverage;
}) {
  const covered = itemCoverage(coverage, section, item.name);
  const sourceHref = item.source ? configFileUrl(home, item.source) : null;
  return (
    <li className="border-b border-line py-3 first:pt-0 last:border-b-0 last:pb-0">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
        <div className="min-w-0">
          <p className="font-mono text-sm font-medium text-fg">{item.name}</p>
          {item.description ? <p className="mt-0.5 text-sm text-fg-muted">{item.description}</p> : null}
        </div>
        {item.source && sourceHref ? (
          <ExternalLink href={sourceHref} className="text-xs">
            {item.source}
          </ExternalLink>
        ) : item.source && !home.managed ? (
          // A path in the config repo means nothing for a managed tenant: its config lives in Tempa.
          <Mono className="text-xs text-fg-subtle">{item.source}</Mono>
        ) : null}
      </div>
      <div className="mt-1.5">
        <WhyLine why={item.why} nodePath={nodePath} linkableNodes={linkable} />
      </div>
      {item.chain ? (
        <WhyChain name={item.name} chain={item.chain} nodePath={nodePath} linkableNodes={linkable} />
      ) : null}
      {covered && coverage ? <CoverageLine item={covered} harnesses={coverage.harnesses} /> : null}
      {item.setting ? (
        <p className="mt-1.5 text-sm">
          <span className="text-fg-muted">value </span>
          <Mono className="text-fg">{formatSettingValue(item.setting.value)}</Mono>
        </p>
      ) : null}
      {item.mcp ? (
        <dl className="mt-1.5 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs">
          <dt className="text-fg-muted">url</dt>
          <dd className="break-all font-mono">{item.mcp.url}</dd>
          <dt className="text-fg-muted">auth</dt>
          <dd className="font-mono">{item.mcp.auth ?? "tempa-device"}</dd>
          <dt className="text-fg-muted">tools</dt>
          <dd className="font-mono">
            {item.mcp.tools ? item.mcp.tools.join(", ") || "none" : "all the endpoint offers"}
          </dd>
        </dl>
      ) : null}
      <Content item={item} />
    </li>
  );
}

/** Items a level on the path added and a lower level removed, or that a lock kept out, with their chain. */
function Removed({
  section,
  removed,
  nodePath,
  linkable,
}: {
  section: string;
  removed: RemovedItem[];
  nodePath: string;
  linkable: ReadonlySet<string>;
}) {
  if (!removed.length) return null;
  return (
    <div className="mt-4 border-t border-line pt-3">
      <p className="text-xs font-medium text-fg-muted">Not here: removed or kept out on the way down</p>
      <ul className="mt-1.5 flex flex-col gap-2" aria-label={`${section} removed on the path`}>
        {removed.map((r) => (
          <li key={r.name}>
            <p className="font-mono text-sm text-fg-muted line-through decoration-fg-subtle">{r.name}</p>
            <WhyChain name={r.name} chain={r.chain} nodePath={nodePath} linkableNodes={linkable} />
          </li>
        ))}
      </ul>
    </div>
  );
}

function Rules({
  rules,
  sources,
  nodePath,
  linkable,
}: {
  rules: { allow: string[]; ask: string[]; deny: string[] };
  sources?: RuleSources;
  nodePath: string;
  linkable: ReadonlySet<string>;
}) {
  const groups: { key: keyof typeof rules; label: string; tone: "ok" | "warn" | "err" }[] = [
    { key: "deny", label: "Deny", tone: "err" },
    { key: "ask", label: "Ask", tone: "warn" },
    { key: "allow", label: "Allow", tone: "ok" },
  ];
  return (
    <div className="grid gap-4 sm:grid-cols-3">
      {groups.map((g) => (
        <div key={g.key}>
          <p className="mb-1.5">
            <Badge tone={g.tone}>{g.label}</Badge>
          </p>
          {rules[g.key].length ? (
            <ul className="flex flex-col gap-1.5">
              {rules[g.key].map((r) => {
                const source = ruleSource(sources, g.key, r);
                return (
                  <li key={r} className="flex flex-col">
                    <Mono>{r}</Mono>
                    {source ? (
                      <span className="text-xs text-fg-muted">
                        <span className="text-fg-subtle">set at </span>
                        <LevelLink path={source} nodePath={nodePath} linkableNodes={linkable} />
                      </span>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="text-sm text-fg-subtle">none</p>
          )}
        </div>
      ))}
    </div>
  );
}

/** The effective profile, one card per section, each item with its why and a link to its file. */
export function ProfileSections({
  sections,
  nodePath,
  linkableNodes,
  home,
  telemetry,
  coverage,
}: {
  sections: ProfileSection[];
  nodePath: string;
  linkableNodes: string[];
  /** Where the config lives: links to an item's file in its repo, none for a managed tenant. */
  home: ConfigHome;
  telemetry: Telemetry;
  coverage?: EffectiveCoverage;
}) {
  const linkable = new Set(linkableNodes);
  return (
    <div className="flex flex-col gap-4">
      <nav aria-label="Profile sections" className="flex flex-wrap gap-2">
        {sections.map((s) => (
          <a
            key={s.key}
            href={`#section-${s.key}`}
            className="rounded-full border border-line bg-bg-elev px-3 py-1 text-xs text-fg-muted hover:border-line-strong hover:text-fg"
          >
            {s.title}
            <span className="ml-1 tempa-num text-fg-subtle">
              {s.rules ? s.rules.allow.length + s.rules.ask.length + s.rules.deny.length : s.items.length}
            </span>
          </a>
        ))}
      </nav>
      {sections.map((s) => (
        <Card key={s.key} id={`section-${s.key}`} title={s.title} description={s.note}>
          {s.rules ? (
            <Rules rules={s.rules} sources={s.ruleSources} nodePath={nodePath} linkable={linkable} />
          ) : s.items.length ? (
            <ul>
              {s.items.map((item) => (
                <Item
                  key={item.key}
                  item={item}
                  section={s.key}
                  nodePath={nodePath}
                  linkable={linkable}
                  home={home}
                  coverage={coverage}
                />
              ))}
            </ul>
          ) : (
            <EmptyState title={`No ${s.title.toLowerCase()} apply here`} />
          )}
          <Removed section={s.title} removed={s.removed} nodePath={nodePath} linkable={linkable} />
          {s.key === "settings" ? (
            <p className="mt-4 border-t border-line pt-3 text-xs text-fg-muted">
              Telemetry {telemetry.enabled ? "on" : "off"} · prompts{" "}
              {telemetry.log_prompts ? "logged" : "not logged"} · tool details{" "}
              {telemetry.log_tool_details ? "logged" : "not logged"}
            </p>
          ) : null}
        </Card>
      ))}
    </div>
  );
}

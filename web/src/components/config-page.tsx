import Link from "next/link";
import type { ReactNode } from "react";
import { CONFIG_TABS, configIntro, type ConfigPageId, type ConfigViewer } from "@/lib/config-pages";
import { HowThisWorks } from "./how-this-works";
import { SubNav } from "./sub-nav";
import { EmptyState, PageHeader } from "./ui";

/** No version yet: what makes the first one, by where the config lives (unknown mode: the Tempa way). */
export function NoVersions({ viewer }: { viewer: ConfigViewer }) {
  return (
    <EmptyState title="No config versions yet">
      {viewer.mode === "git" ? (
        "The first valid commit on the config repository's branch makes the first one."
      ) : viewer.canEdit ? (
        <>
          <Link href="/config/drafts" className="underline">
            Start a draft
          </Link>{" "}
          and publish it to make the first one.
        </>
      ) : (
        "Platform owners publish a draft to make the first one."
      )}
    </EmptyState>
  );
}

const TAB_HREF: Record<Exclude<ConfigPageId, "library">, string> = {
  overview: "/config",
  drafts: "/config/drafts",
  versions: "/config/versions",
  rollout: "/config/rollout",
  source: "/config/source",
};

/**
 * The top of every Config sub-page: its header, the Config tab bar and the "How this works" intro for the
 * viewer's role and the tenant's mode. A new sub-page adds its tab in `CONFIG_TABS` and its intro in
 * `lib/config-pages.ts`.
 */
export function ConfigPageTop({
  page,
  title,
  viewer,
  actions,
}: {
  page: Exclude<ConfigPageId, "library">;
  title: string;
  viewer: ConfigViewer;
  actions?: ReactNode;
}) {
  return (
    <>
      <PageHeader eyebrow="Config" title={title} actions={actions} />
      <SubNav label="Config" links={CONFIG_TABS} current={TAB_HREF[page]} />
      <HowThisWorks id={`config-${page}`} intro={configIntro(page, viewer)} />
    </>
  );
}

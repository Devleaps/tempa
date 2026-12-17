import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { NoConfigYet } from "@/components/config-home";
import { ConfigPageTop } from "@/components/config-page";
import { LegacyConfigAnchor } from "@/components/legacy-anchor";
import { NoAccess } from "@/components/no-access";
import { Card, ExternalLink, Mono, secondaryButtonClass } from "@/components/ui";
import { ModeBadge } from "@/components/why";
import { configHome, type ConfigHome } from "@/lib/config-home";
import { configViewer, tabBlurbs } from "@/lib/config-pages";
import { configRepo } from "@/lib/env";
import { hasPermission, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import { MODES, modeInfo } from "@/lib/why";

export const metadata: Metadata = { title: "Config" };

/** Where the tenant's config lives: Tempa (drafts) or its own Git repo, linked when there is a page for it. */
function WhereItLives({ home }: { home: ConfigHome }) {
  if (home.managed) {
    return <>The config is managed in Tempa: it changes when a draft is published.</>;
  }
  if (!home.name) return <>The config comes from a Git repository.</>;
  const repo = home.url ? <ExternalLink href={home.url}>{home.name}</ExternalLink> : <Mono>{home.name}</Mono>;
  return (
    <>
      The config comes from {repo}: a valid commit on its branch becomes the live version. Change it there by
      pull request, or prepare the change in a draft here.
    </>
  );
}

/**
 * The Config overview (TEMPA-270): what Config is and how it works in this tenant, the live version, what each
 * tab is for, and the modes. Old `/config#anchor` links are sent on to the page that holds that part now.
 */
export default async function ConfigPage() {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "config.read")) {
    return <NoAccess section="Config" roles={rolesWith("config.read")} />;
  }
  const drafts = await load((api) => api.drafts());
  const listing = "data" in drafts ? drafts.data : null;
  const viewer = configViewer(me.roles, listing?.mode ?? null);
  const home = configHome(listing, configRepo());
  const open = listing?.drafts.filter((d) => d.status === "open").length ?? 0;

  return (
    <>
      <LegacyConfigAnchor />
      <ConfigPageTop page="overview" title="Config" viewer={viewer} />

      {"error" in drafts ? <ApiErrorState error={drafts.error} what="the config" /> : null}
      {listing && listing.live === null ? (
        <div className="mb-4">
          <NoConfigYet canEdit={viewer.canEdit} />
        </div>
      ) : null}

      {listing && listing.live ? (
        <Card
          title="Live now"
          className="mb-4"
          actions={
            <Link href="/config/versions" className={secondaryButtonClass}>
              Versions
            </Link>
          }
        >
          <p className="text-sm">
            Version <Mono>{listing.live.ref}</Mono> is live.{" "}
            {open ? (
              <Link href="/config/drafts" className="underline">
                {open} open draft{open === 1 ? "" : "s"}
              </Link>
            ) : (
              "No open drafts."
            )}
          </p>
          <p className="mt-1 text-sm text-fg-muted">
            <WhereItLives home={home} />
          </p>
        </Card>
      ) : null}

      <Card title="Where things are" className="mb-4">
        <ul className="flex flex-col gap-3">
          {tabBlurbs(viewer).map((tab) => (
            <li key={tab.href} className="text-sm">
              <Link href={tab.href} className="font-medium text-fg underline-offset-2 hover:underline">
                {tab.label}
              </Link>
              <span className="block text-fg-muted">{tab.text}</span>
            </li>
          ))}
          <li className="text-sm">
            <Link
              href="/catalogue/library"
              className="font-medium text-fg underline-offset-2 hover:underline"
            >
              Library
            </Link>
            <span className="block text-fg-muted">
              Ready-made packs to add to a node, and the packs your config subscribes to.
            </span>
          </li>
        </ul>
      </Card>

      <Card
        id="modes"
        title="Modes"
        description="Every setting a level of the tree sets has a mode: how much the levels below it may change"
      >
        <dl className="flex flex-col gap-2 text-sm">
          {MODES.map((mode) => (
            <div key={mode} className="flex flex-wrap items-center gap-2">
              <dt>
                <ModeBadge mode={mode} />
              </dt>
              <dd className="text-fg-muted">{modeInfo(mode).description}</dd>
            </div>
          ))}
        </dl>
      </Card>
    </>
  );
}

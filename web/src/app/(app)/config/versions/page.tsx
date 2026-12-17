import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { ConfigPageTop, NoVersions } from "@/components/config-page";
import { NoAccess } from "@/components/no-access";
import { RouteDialog } from "@/components/route-dialog";
import { StatusLegend } from "@/components/sub-nav";
import { Card } from "@/components/ui";
import {
  CompareForm,
  CompareLinks,
  VersionCompare,
  VersionDetail,
  VersionsTable,
} from "@/components/version-views";
import type { ConfigVersion } from "@/lib/api-types";
import { configHome, type ConfigHome } from "@/lib/config-home";
import { VERSION_LEGEND, configViewer } from "@/lib/config-pages";
import { configRepo } from "@/lib/env";
import { hasPermission, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import {
  VERSIONS_HREF,
  againstLabel,
  originLabel,
  parseVersionQuery,
  versionName,
  type VersionQuery,
} from "@/lib/versions";

export const metadata: Metadata = { title: "Config versions" };

/** One version opened (`?version=<id>`, `&file=<path>`): loaded here, shown in a dialog over the list. */
async function VersionDialog({ id, file, home }: { id: string; file: string | null; home: ConfigHome }) {
  const [version, files, opened] = await Promise.all([
    load((api) => api.configVersion(id)),
    load((api) => api.configVersionFiles(id)),
    file ? load((api) => api.configVersionFile(id, file)) : Promise.resolve(null),
  ]);
  if ("error" in version) {
    return (
      <RouteDialog closeHref={VERSIONS_HREF} title="Config version">
        <ApiErrorState error={version.error} what="this config version" />
      </RouteDialog>
    );
  }
  const v: ConfigVersion = version.data;
  return (
    <RouteDialog
      closeHref={VERSIONS_HREF}
      title={`Version ${versionName(v)}`}
      description={originLabel(v)}
      // Roll back to this version (TEMPA-247) goes next to the compare links.
      actions={<CompareLinks version={v} />}
    >
      <VersionDetail
        version={v}
        home={home}
        files={"data" in files ? files.data.files : null}
        filesNote={
          "error" in files ? <ApiErrorState error={files.error} what="this version's files" /> : null
        }
        file={opened && "data" in opened ? opened.data : null}
      />
      {opened && "error" in opened ? <ApiErrorState error={opened.error} what="this file" /> : null}
    </RouteDialog>
  );
}

/** Two versions compared (`?compare=<id>&against=<id|previous|live>`). */
async function CompareDialog({ query }: { query: VersionQuery }) {
  const id = query.compare ?? "";
  const diff = await load((api) => api.configVersionDiff(id, query.against ?? undefined));
  return (
    <RouteDialog
      closeHref={VERSIONS_HREF}
      title="Compare versions"
      description={`Against ${againstLabel(query.against, null)}`}
    >
      {"error" in diff ? (
        <ApiErrorState error={diff.error} what="the compare" />
      ) : (
        <VersionCompare diff={diff.data} />
      )}
    </RouteDialog>
  );
}

/**
 * The config versions (TEMPA-270, TEMPA-271): the last 100, newest first, with their status, where each came
 * from and who brought it in, and what each status means. Open one for its draft, issues and files, or compare
 * two; both are dialogs over this page, deep-linkable through the query.
 */
export default async function VersionsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "config.read")) {
    return <NoAccess section="Config" roles={rolesWith("config.read")} />;
  }
  const query = parseVersionQuery(await searchParams);
  const [versions, drafts] = await Promise.all([
    load((api) => api.configVersions()),
    load((api) => api.drafts()),
  ]);
  const listing = "data" in drafts ? drafts.data : null;
  const viewer = configViewer(me.roles, listing?.mode ?? null);
  const home = configHome(listing, configRepo());
  const list = "data" in versions ? versions.data.versions : [];

  return (
    <>
      <ConfigPageTop page="versions" title="Versions" viewer={viewer} />
      <Card
        id="versions"
        title="Versions"
        description="The last 100, newest first. Open one for its draft, issues and files, or compare two."
      >
        {"error" in versions ? (
          <ApiErrorState error={versions.error} what="config versions" />
        ) : list.length ? (
          <>
            {list.length > 1 ? (
              <div id="compare" className="mb-4 border-b border-line pb-4">
                <CompareForm versions={list} compare={query.compare} against={query.against} />
              </div>
            ) : null}
            <VersionsTable versions={list} home={home} />
            <StatusLegend label="Version statuses" entries={VERSION_LEGEND} />
          </>
        ) : (
          <NoVersions viewer={viewer} />
        )}
      </Card>
      {query.compare ? (
        <CompareDialog query={query} />
      ) : query.version ? (
        <VersionDialog id={query.version} file={query.file} home={home} />
      ) : null}
    </>
  );
}

import { ChevronRight } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import type { ConfigVersion, VersionDiff, VersionFile, VersionFiles } from "@/lib/api-types";
import { versionCommitUrl, type ConfigHome } from "@/lib/config-home";
import { versionTone } from "@/lib/config-pages";
import { formatDateTime } from "@/lib/format";
import { overlayCommitUrl } from "@/lib/github";
import {
  fileSize,
  issueText,
  originLabel,
  publishedBy,
  versionName,
  versionOrigin,
  versionsHref,
} from "@/lib/versions";
import { shortSha } from "@/lib/why";
import { FileDiffs, SemanticSummary } from "./config-diff";
import { Badge, ExternalLink, Mono, TableFrame, buttonClass, inputClass, labelClass, td, th } from "./ui";

/**
 * The Versions page's parts (TEMPA-271): the list with where each version came from and who brought it in,
 * the compare form, a version opened (its provenance, issues and files, read-only) and two versions compared.
 * Server components: the page loads the data and opens the dialogs from its query.
 */

/** A version's commit in the tenant's own repo; null for anything but a Git sync, or a home without links. */
export function commitHref(home: ConfigHome, version: ConfigVersion): string | null {
  if (versionOrigin(version) !== "git") return null;
  return versionCommitUrl(home, { sha: version.base_sha ?? version.sha, source: version.source });
}

function StatusBadge({ version }: { version: ConfigVersion }) {
  const status = version.live ? "live" : version.status;
  return <Badge tone={versionTone(status)}>{status}</Badge>;
}

/** Where the version came from, with the draft's title when there is one. */
function SourceCell({ version }: { version: ConfigVersion }) {
  return (
    <>
      {originLabel(version)}
      {version.draft ? (
        <span className="block max-w-56 truncate text-xs text-fg-subtle" title={version.draft.title}>
          {version.draft.title}
        </span>
      ) : null}
      {version.rolled_back ? <span className="block text-xs text-fg-subtle">rolled back to</span> : null}
    </>
  );
}

function Issues({ version }: { version: ConfigVersion }) {
  if (!version.errors.length) return <span className="text-xs text-fg-subtle">none</span>;
  return (
    <details>
      <summary className="flex items-center gap-1 text-xs text-fg-muted hover:text-fg">
        <ChevronRight className="tempa-chevron size-3.5 transition-transform" aria-hidden />
        {version.errors.length} issue{version.errors.length === 1 ? "" : "s"}
      </summary>
      <IssueList version={version} />
    </details>
  );
}

function IssueList({ version }: { version: ConfigVersion }) {
  return (
    <ul className="mt-1 flex flex-col gap-1">
      {version.errors.map((e, i) => (
        <li key={i} className="font-mono text-xs text-fg">
          {issueText(e)}
        </li>
      ))}
    </ul>
  );
}

/** The versions, newest first: open one by its name; Git syncs link their commit in the tenant's repo. */
export function VersionsTable({ versions, home }: { versions: ConfigVersion[]; home: ConfigHome }) {
  return (
    <TableFrame label="Config versions">
      <thead>
        <tr>
          <th className={th}>Version</th>
          <th className={th}>Source</th>
          <th className={th}>Published by</th>
          <th className={th}>Status</th>
          <th className={th}>Validated</th>
          <th className={th}>Published</th>
          <th className={th}>Issues</th>
        </tr>
      </thead>
      <tbody>
        {versions.map((v) => {
          const commit = commitHref(home, v);
          return (
            <tr key={v.id}>
              <td className={td}>
                <Link
                  href={versionsHref({ version: v.id })}
                  scroll={false}
                  className="font-medium underline-offset-2 hover:underline"
                >
                  <Mono>{versionName(v)}</Mono>
                </Link>
                {commit ? (
                  <ExternalLink href={commit} className="ml-1 text-xs">
                    commit
                  </ExternalLink>
                ) : null}
                {v.overlay_sha && v.overlay_repo ? (
                  <>
                    {" + "}
                    <ExternalLink href={overlayCommitUrl(v.overlay_repo, v.overlay_sha)}>
                      <Mono>{shortSha(v.overlay_sha)}</Mono>
                    </ExternalLink>{" "}
                    <span className="text-xs text-fg-subtle">overlay</span>
                  </>
                ) : null}
              </td>
              <td className={td}>
                <SourceCell version={v} />
              </td>
              <td className={`${td} text-fg-muted`}>{publishedBy(v.created_by)}</td>
              <td className={td}>
                <StatusBadge version={v} />
              </td>
              <td className={`${td} whitespace-nowrap text-fg-muted`}>{formatDateTime(v.validated_at)}</td>
              <td className={`${td} whitespace-nowrap text-fg-muted`}>{formatDateTime(v.published_at)}</td>
              <td className={td}>
                <Issues version={v} />
              </td>
            </tr>
          );
        })}
      </tbody>
    </TableFrame>
  );
}

function optionLabel(v: ConfigVersion): string {
  return `${versionName(v)} · ${originLabel(v)} · ${formatDateTime(v.created_at ?? v.published_at)}`;
}

/** Pick two versions to compare; a plain GET form, so it works before any script loads. */
export function CompareForm({
  versions,
  compare,
  against,
}: {
  versions: ConfigVersion[];
  compare: string | null;
  against: string | null;
}) {
  return (
    <form method="get" action={versionsHref()} className="flex flex-col gap-3 sm:flex-row sm:items-end">
      <label className="min-w-0 flex-1">
        <span className={labelClass}>Compare</span>
        <select name="compare" defaultValue={compare ?? versions[0]?.id} className={inputClass} required>
          {versions.map((v) => (
            <option key={v.id} value={v.id}>
              {optionLabel(v)}
            </option>
          ))}
        </select>
      </label>
      <label className="min-w-0 flex-1">
        <span className={labelClass}>With</span>
        <select name="against" defaultValue={against ?? "previous"} className={inputClass}>
          <option value="previous">the version published before it</option>
          <option value="live">the live version</option>
          {versions.map((v) => (
            <option key={v.id} value={v.id}>
              {optionLabel(v)}
            </option>
          ))}
        </select>
      </label>
      <button type="submit" className={buttonClass}>
        Compare
      </button>
    </form>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-xs font-medium text-fg-muted">{label}</dt>
      <dd className="min-w-0 text-sm break-words">{children}</dd>
    </>
  );
}

/** Where the version came from: the Git sync, the draft (with its pack), the upload; and a rollback to it. */
function Provenance({ version, home }: { version: ConfigVersion; home: ConfigHome }) {
  const commit = commitHref(home, version);
  const pack = version.draft?.pack;
  return (
    <dl className="grid grid-cols-[minmax(7rem,auto)_1fr] gap-x-4 gap-y-2">
      <Row label="Status">
        <StatusBadge version={version} />
      </Row>
      <Row label="Source">
        {originLabel(version)}
        {pack ? (
          <span className="text-fg-muted">
            {" "}
            ({pack.kind} {pack.pack} {pack.version})
          </span>
        ) : null}
      </Row>
      <Row label="Published by">{publishedBy(version.created_by)}</Row>
      {version.draft ? (
        <Row label="Draft">
          <Link
            href={`/config/drafts/${encodeURIComponent(version.draft.id)}`}
            className="underline underline-offset-2"
          >
            {version.draft.title}
          </Link>
        </Row>
      ) : null}
      <Row label={versionOrigin(version) === "git" ? "Commit" : "Reference"}>
        {commit ? (
          <ExternalLink href={commit}>
            <Mono>{versionName(version)}</Mono>
          </ExternalLink>
        ) : (
          <Mono>{version.source_ref ?? version.sha}</Mono>
        )}
      </Row>
      {version.rolled_back ? (
        <Row label="Rolled back to">
          by {publishedBy(version.rolled_back.by)}, {formatDateTime(version.rolled_back.at)}
        </Row>
      ) : null}
      <Row label="Created">{formatDateTime(version.created_at)}</Row>
      <Row label="Validated">{formatDateTime(version.validated_at)}</Row>
      <Row label="Published">{formatDateTime(version.published_at)}</Row>
    </dl>
  );
}

/** The version's files, each opened read-only below the list. */
function FileList({
  version,
  files,
  open,
}: {
  version: ConfigVersion;
  files: VersionFiles["files"];
  open: VersionFile | null;
}) {
  return (
    <div className="flex flex-col gap-2">
      <ul className="max-h-64 overflow-y-auto rounded-md border border-line">
        {files.map((f) => (
          <li
            key={f.path}
            className="flex justify-between gap-3 border-b border-line px-2 py-1 last:border-b-0"
          >
            <Link
              href={versionsHref({ version: version.id, file: f.path })}
              scroll={false}
              aria-current={open?.path === f.path ? "true" : undefined}
              className="min-w-0 truncate font-mono text-xs hover:underline aria-[current]:font-semibold"
            >
              {f.path}
            </Link>
            <span className="shrink-0 text-xs text-fg-subtle">{fileSize(f.size)}</span>
          </li>
        ))}
      </ul>
      {open ? (
        <section aria-label={`The file ${open.path}, read-only`}>
          <p className="mb-1 text-xs text-fg-muted">
            <Mono>{open.path}</Mono> as it was published (read-only)
          </p>
          {open.text === null ? (
            <p className="text-xs text-fg-muted">A binary file: nothing to show.</p>
          ) : (
            <pre className="max-h-96 overflow-auto rounded-md border border-line bg-bg-inset p-2 font-mono text-xs">
              {open.text}
            </pre>
          )}
        </section>
      ) : null}
    </div>
  );
}

/**
 * One version opened: where it came from, the validator's issues and its files. `files` null: the version is
 * from before the config store (`filesNote` says so). Roll back (TEMPA-247) goes in the dialog's actions.
 */
export function VersionDetail({
  version,
  home,
  files,
  filesNote,
  file,
}: {
  version: ConfigVersion;
  home: ConfigHome;
  files: VersionFiles["files"] | null;
  filesNote?: ReactNode;
  file: VersionFile | null;
}) {
  return (
    <div className="flex flex-col gap-4">
      <Provenance version={version} home={home} />
      <section aria-label="Issues">
        <h3 className="mb-1 text-xs font-semibold text-fg">Validator issues</h3>
        {version.errors.length ? (
          <IssueList version={version} />
        ) : (
          <p className="text-xs text-fg-muted">None.</p>
        )}
      </section>
      <section aria-label="Files">
        <h3 className="mb-1 text-xs font-semibold text-fg">Files{files ? ` (${files.length})` : ""}</h3>
        {files ? (
          <FileList version={version} files={files} open={file} />
        ) : (
          <div className="text-xs text-fg-muted">{filesNote}</div>
        )}
      </section>
    </div>
  );
}

/** Links from an opened version to a compare: with the version before it, and with live unless it is live. */
export function CompareLinks({ version }: { version: ConfigVersion }) {
  return (
    <>
      <Link
        href={versionsHref({ compare: version.id, against: "previous" })}
        scroll={false}
        className="text-sm underline underline-offset-2"
      >
        Compare with the version before
      </Link>
      {version.live ? null : (
        <Link
          href={versionsHref({ compare: version.id, against: "live" })}
          scroll={false}
          className="text-sm underline underline-offset-2"
        >
          Compare with live
        </Link>
      )}
    </>
  );
}

/** Two versions compared: the summary, what it means for nodes, settings and assets, then each file. */
export function VersionCompare({ diff }: { diff: VersionDiff }) {
  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm text-fg-muted">
        <Link href={versionsHref({ version: diff.version.id })} scroll={false} className="underline">
          <Mono>{versionName({ sha: diff.version.ref })}</Mono>
        </Link>{" "}
        against{" "}
        {diff.against ? (
          <Link href={versionsHref({ version: diff.against.id })} scroll={false} className="underline">
            <Mono>{versionName({ sha: diff.against.ref })}</Mono>
          </Link>
        ) : (
          "nothing before it (everything in it is new)"
        )}
        : {diff.summary.added} added, {diff.summary.changed} changed, {diff.summary.removed} removed.
      </p>
      <SemanticSummary
        semantic={diff.semantic}
        unknown="One of the two versions did not pass validation: only the file changes are shown."
      />
      {diff.files.length ? (
        <FileDiffs files={diff.files} />
      ) : (
        <p className="text-sm text-fg-muted">The two versions have the same files.</p>
      )}
    </div>
  );
}

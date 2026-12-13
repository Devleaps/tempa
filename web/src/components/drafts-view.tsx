"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type ChangeEvent, type FormEvent } from "react";
import type { DraftLink, DraftTab } from "@/lib/add-node";
import { createApiClient } from "@/lib/api";
import type { ConfigDraft, DraftDiff, DraftList, DraftPreview, RoleBinding } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import {
  approvalText,
  canApprove,
  compareProfiles,
  issueText,
  looksLikePath,
  mayDiscard,
  originLabel,
  originText,
  publishHint,
  uploadPackage,
  uploadProblem,
  type DraftAccess,
} from "@/lib/drafts";
import { formatDateTime } from "@/lib/format";
import { pullRequestLink } from "@/lib/source-switch";
import { canaryChoices } from "@/lib/rollout";
import { AssetEditor } from "./asset-editor";
import { FileDiffs, SemanticSummary } from "./config-diff";
import { PolicyEditor } from "./policy-editor";
import { Dialog } from "./dialog";
import { NodePicker, type PickerNode } from "./node-picker";
import { FormAlert } from "./form-alert";
import { TreeEditor } from "./tree-editor";
import {
  Badge,
  Card,
  EmptyState,
  ExternalLink,
  Mono,
  TableFrame,
  buttonClass,
  cn,
  dangerButtonClass,
  inputClass,
  labelClass,
  secondaryButtonClass,
  td,
  th,
} from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });

const STATUS_TONE = { open: "ok", published: "strong", discarded: "neutral" } as const;

/** A draft's tabs: the four editors, then the diff against live and the preview of a node. */
export const DRAFT_TABS: readonly (readonly [DraftTab, string])[] = [
  ["tree", "Tree"],
  ["assets", "Assets"],
  ["policies", "Policies"],
  ["files", "Files"],
  ["diff", "Diff against live"],
  ["preview", "Preview"],
];

/** Publish, with the reason beside it when it is off (and tied to it for screen readers). */
export function PublishButton({
  draft,
  onPublish,
}: {
  draft: Pick<ConfigDraft, "publish">;
  onPublish: () => void;
}) {
  const allowed = draft.publish.allowed;
  return (
    <span className="flex flex-wrap items-center gap-2">
      {allowed ? null : (
        <span id="publish-reason" className="max-w-xs text-xs text-fg-muted">
          {draft.publish.reason ?? "This draft cannot be published."}
        </span>
      )}
      <button
        type="button"
        className={buttonClass}
        disabled={!allowed}
        aria-describedby={allowed ? undefined : "publish-reason"}
        onClick={onPublish}
      >
        Publish
      </button>
    </span>
  );
}

/**
 * The tenant's drafts, and (for platform owners) starting a new one or uploading a config package. Standards
 * owners (`canStart`, config.edit_content) start a draft too, not from a package.
 */
export function DraftsList({
  initial,
  canEdit,
  canStart = canEdit,
}: {
  initial: DraftList;
  canEdit: boolean;
  canStart?: boolean;
}) {
  const router = useRouter();
  const [all, setAll] = useState(false);
  const [title, setTitle] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [progress, setProgress] = useState(0);
  const { data, error } = useQuery({
    queryKey: ["drafts", all],
    queryFn: () => api.drafts(all ? "all" : "open"),
    initialData: all ? undefined : initial,
  });
  const open = (draft: ConfigDraft) => router.push(`/config/drafts/${encodeURIComponent(draft.id)}`);
  const create = useMutation({
    mutationFn: () => api.createDraft(title.trim() ? { title: title.trim() } : {}),
    onSuccess: open,
  });
  const upload = useMutation({
    mutationFn: (chosen: File) => {
      setProgress(0);
      return uploadPackage(chosen, { title, onProgress: setProgress });
    },
    onSuccess: open,
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    create.mutate();
  };
  const choose = (event: ChangeEvent<HTMLInputElement>) => {
    const chosen = event.target.files?.[0] ?? null;
    setFile(chosen);
    setProblem(chosen ? uploadProblem(chosen) : null);
  };
  const list = data ?? initial;

  return (
    <>
      <FormAlert error={create.error ?? upload.error ?? error} />
      {list.refusal ? (
        <p className="mb-3 rounded-md border border-warn/40 px-3 py-2 text-sm text-fg">
          {list.refusal}. Drafts can still be made and previewed here.
        </p>
      ) : null}
      {canStart ? (
        <form onSubmit={submit} className="mb-4 grid gap-3 sm:grid-cols-[1fr_auto]">
          <div>
            <label htmlFor="draft-title" className={labelClass}>
              {list.live ? "New draft from the live version" : "New draft: the tenant's first config"}
            </label>
            <input
              id="draft-title"
              placeholder="What the change is for"
              value={title}
              maxLength={200}
              onChange={(e) => setTitle(e.target.value)}
              className={inputClass}
            />
          </div>
          <div className="flex items-start sm:pt-5">
            <button type="submit" className={buttonClass} disabled={create.isPending}>
              New draft
            </button>
          </div>
        </form>
      ) : null}
      {canEdit ? (
        <div className="mb-4">
          <label htmlFor="draft-package" className={labelClass}>
            Or upload a package: a .zip or .tar.gz of the whole config tree (with the title above, if any)
          </label>
          <div className="flex flex-wrap items-center gap-3">
            <input
              id="draft-package"
              type="file"
              accept=".zip,.tar.gz,.tgz,application/zip,application/gzip"
              onChange={choose}
              className="text-sm"
            />
            <button
              type="button"
              className={secondaryButtonClass}
              disabled={!file || problem !== null || upload.isPending}
              onClick={() => file && upload.mutate(file)}
            >
              Upload package
            </button>
            {upload.isPending ? (
              <span className="flex items-center gap-2 text-xs text-fg-muted">
                <progress value={progress} max={1} aria-label="Upload progress" className="h-2 w-40" />
                {progress < 1 ? `${Math.round(progress * 100)}%` : "validating…"}
              </span>
            ) : null}
          </div>
          {problem ? (
            <p role="alert" className="mt-1 text-xs text-err">
              {problem}
            </p>
          ) : null}
        </div>
      ) : null}
      <label className="mb-2 flex items-center gap-2 text-xs text-fg-muted">
        <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
        Also published and discarded drafts
      </label>
      {list.drafts.length ? (
        <TableFrame label="Drafts">
          <thead>
            <tr>
              <th className={th}>Draft</th>
              <th className={th}>Status</th>
              <th className={th}>Base</th>
              <th className={th}>Issues</th>
              <th className={th}>Changed</th>
            </tr>
          </thead>
          <tbody>
            {list.drafts.map((d) => (
              <tr key={d.id}>
                <td className={td}>
                  <Link
                    href={`/config/drafts/${encodeURIComponent(d.id)}`}
                    className="font-medium hover:underline"
                  >
                    {d.title}
                  </Link>
                  <span className="block text-xs text-fg-subtle">
                    {d.created_by}
                    {d.origin ? ` · ${originLabel(d.origin)}` : null}
                  </span>
                </td>
                <td className={td}>
                  <Badge tone={STATUS_TONE[d.status]}>{d.status}</Badge>
                </td>
                <td className={td}>
                  <Mono>{d.base?.ref ?? "first config"}</Mono>{" "}
                  {d.status === "open" && !d.base_is_live ? <Badge tone="warn">behind live</Badge> : null}
                </td>
                <td className={td}>
                  {d.errors ? <Badge tone="err">{d.errors} errors</Badge> : <Badge tone="ok">valid</Badge>}
                </td>
                <td className={`${td} whitespace-nowrap text-fg-muted`}>
                  {formatDateTime(d.updated_at)} (rev {d.revision})
                </td>
              </tr>
            ))}
          </tbody>
        </TableFrame>
      ) : (
        <EmptyState title="No drafts">
          {canStart
            ? "Start one to change the config here."
            : "Platform owners and standards owners start drafts."}
        </EmptyState>
      )}
    </>
  );
}

function DiffView({ diff }: { diff: DraftDiff }) {
  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm text-fg-muted">
        Against {diff.against === "live" ? "the live version" : "the draft's base"}{" "}
        <Mono>{diff.version?.ref ?? "(none)"}</Mono>: {diff.summary.added} added, {diff.summary.changed}{" "}
        changed, {diff.summary.removed} removed.
      </p>
      <SemanticSummary
        semantic={diff.semantic}
        unknown={`The draft has ${diff.errors} error(s): what it means shows once it is valid.`}
      />
      <FileDiffs files={diff.files} />
    </div>
  );
}

function PreviewView({ preview }: { preview: DraftPreview }) {
  const rows = compareProfiles(preview.draft?.profile ?? null, preview.live?.profile ?? null);
  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm">
        {preview.changed ? (
          <Badge tone="warn">the profile changes</Badge>
        ) : (
          <Badge tone="ok">same as live</Badge>
        )}{" "}
        {preview.live === null ? "Not live yet: new in the draft." : null}
        {preview.draft === null
          ? preview.draft_errors
            ? `The draft has ${preview.draft_errors} error(s).`
            : "Not in the draft: removed."
          : null}
      </p>
      <TableFrame label="Effective profile, draft and live">
        <thead>
          <tr>
            <th className={th}>Item</th>
            <th className={th}>With the draft</th>
            <th className={th}>Live</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.label}>
              <th scope="row" className={`${td} text-left font-normal text-fg-muted`}>
                {row.label}
              </th>
              <td className={td}>
                {row.draft.map((item) => (
                  <Mono key={item} className={cn("mr-2", row.added.includes(item) && "text-ok")}>
                    {row.added.includes(item) ? `+${item}` : item}
                  </Mono>
                ))}
              </td>
              <td className={td}>
                {row.live.map((item) => (
                  <Mono
                    key={item}
                    className={cn("mr-2", row.removed.includes(item) && "text-err line-through")}
                  >
                    {item}
                  </Mono>
                ))}
              </td>
            </tr>
          ))}
        </tbody>
      </TableFrame>
      {preview.explain ? (
        <p className="text-sm">
          Decision with the draft: <Badge>{preview.explain.draft?.decision ?? "n/a"}</Badge>{" "}
          {preview.explain.draft?.policy_ids.join(", ")} · live:{" "}
          <Badge>{preview.explain.live?.decision ?? "n/a"}</Badge>{" "}
          {preview.explain.live?.policy_ids.join(", ")}
        </p>
      ) : null}
    </div>
  );
}

/**
 * One draft: the Tree tab (TEMPA-085: nodes, repos, groups and settings as forms), the Assets tab (TEMPA-086:
 * standards, skills, commands, subagents and MCP endpoints), its files with a simple text editor for one file
 * at a time (validated on every save), the issues, the diff against live, a preview of a node's effective
 * profile with the draft next to live, and rebase, publish and discard. The Policies tab (TEMPA-087) edits
 * the Rego bundles and runs their unit tests and sample events.
 */
export function DraftEditor({
  initial,
  canEdit,
  canEditContent = false,
  canPublish,
  nodes,
  viewer,
  link,
}: {
  initial: ConfigDraft;
  canEdit: boolean;
  /** config.edit_content (standards owners, TEMPA-280): the content kinds in the Assets tab, nothing else. */
  canEditContent?: boolean;
  canPublish: boolean;
  /** The live tree, for choosing nodes (the preview also offers nodes new in the draft). */
  nodes: readonly PickerNode[];
  /** Who is looking, for approving (TEMPA-088). */
  viewer?: { email: string; roles: RoleBinding[] };
  /** The tab to open, and the add panel (the Tree page's "Add a team"), from the page's query. */
  link?: DraftLink;
}) {
  const queryClient = useQueryClient();
  const key = ["draft", initial.id];
  const [canary, setCanary] = useState<string[]>([]);
  const { data: draft, error } = useQuery({
    queryKey: key,
    queryFn: () => api.draft(initial.id),
    initialData: initial,
  });
  // The draft's own tree (shared with the Tree tab): a node new in the draft can be previewed too.
  const draftTree = useQuery({
    queryKey: ["draft-tree", draft.id, draft.revision],
    queryFn: () => api.draftTree(draft.id),
  });
  const previewNodes: readonly PickerNode[] = draftTree.data?.nodes ?? nodes;
  const [path, setPath] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [newPath, setNewPath] = useState("");
  const [status, setStatus] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<"publish" | "discard" | "delete" | null>(null);
  const [diff, setDiff] = useState<DraftDiff | null>(null);
  const [preview, setPreview] = useState<DraftPreview | null>(null);
  const [node, setNode] = useState(nodes[0]?.id ?? "");
  const [user, setUser] = useState("");
  const [command, setCommand] = useState("");
  const [tab, setTab] = useState<DraftTab>(link?.tab ?? (!canEdit && canEditContent ? "assets" : "tree"));
  const open = draft.status === "open";
  const editable = open && canEdit;
  const access: DraftAccess = canEdit ? "all" : canEditContent ? "content" : "none";
  // Standards owners change the content kinds in the Assets tab, rebase, and discard their own drafts.
  const authoring = open && access !== "none";
  const discardable = open && mayDiscard(access, draft, viewer?.email);

  const changed = (next: ConfigDraft, text: string) => {
    queryClient.setQueryData(key, next);
    setDiff(null);
    setPreview(null);
    setStatus(text);
  };
  const load = useMutation({
    mutationFn: (file: string) => api.draftFile(draft.id, file),
    onSuccess: (file) => {
      setPath(file.path);
      setText(file.content ?? "");
      setStatus(file.binary ? `${file.path} is a binary file: it cannot be edited here.` : null);
    },
  });
  const save = useMutation({
    mutationFn: () => api.putDraftFile(draft.id, { path: path!, content: text, revision: draft.revision }),
    onSuccess: (next) =>
      changed(
        next,
        next.valid ? `${path} saved; the draft is valid.` : `${path} saved; the draft has errors.`,
      ),
  });
  const remove = useMutation({
    mutationFn: () => api.deleteDraftFile(draft.id, path!, draft.revision),
    onSuccess: (next) => {
      setConfirm(null);
      setPath(null);
      changed(next, `${path} removed.`);
    },
  });
  const showDiff = useMutation({
    mutationFn: () => api.draftDiff(draft.id),
    onSuccess: setDiff,
  });
  const runPreview = useMutation({
    mutationFn: (target?: string) =>
      api.previewDraft(draft.id, {
        node: (target ?? node).trim(),
        ...(user.trim() ? { user: user.trim() } : {}),
        ...(command.trim() ? { tool: "Bash", input: { command: command.trim() } } : {}),
      }),
    onSuccess: setPreview,
  });
  const rebase = useMutation({
    mutationFn: () => api.rebaseDraft(draft.id, { revision: draft.revision }),
    onSuccess: (next) => changed(next, next.rebased ? "Rebased onto the live version." : "Already on live."),
  });
  const publish = useMutation({
    mutationFn: () => api.publishDraft(draft.id, draft.revision, canary),
    onSuccess: (next) => {
      setConfirm(null);
      changed(
        next,
        next.rollout
          ? `Staged on ${next.rollout.nodes.join(", ")}: promote or abort it on the Rollout page.`
          : `Published as the live version (${next.version.source}).`,
      );
    },
  });
  const approve = useMutation({
    mutationFn: () => api.approveDraft(draft.id, draft.revision),
    onSuccess: (next) => changed(next, "Approved this revision."),
  });
  const withdraw = useMutation({
    mutationFn: () => api.withdrawDraftApproval(draft.id, draft.revision),
    onSuccess: (next) => changed(next, "Approval withdrawn."),
  });
  const approvals = draft.approvals;
  const mine = approvals?.approvals.some((a) => a.approver.toLowerCase() === viewer?.email.toLowerCase());
  const mayApprove = open && !!viewer && canApprove(viewer.roles, approvals, viewer.email) && !mine;
  const pullRequest = useMutation({
    mutationFn: () => api.openDraftPullRequest(draft.id, draft.revision),
    onSuccess: (next) =>
      changed(next, `Pushed ${next.pull_request?.branch ?? "the branch"} to the config repo.`),
  });
  const discard = useMutation({
    mutationFn: () => api.discardDraft(draft.id, draft.revision),
    onSuccess: (next) => {
      setConfirm(null);
      changed(next, "Discarded.");
    },
  });

  const addFile = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!looksLikePath(newPath)) {
      setStatus("Give a relative path, for example standards/new-standard.md.");
      return;
    }
    setPath(newPath.trim());
    setText("");
    setNewPath("");
    setStatus(`${newPath.trim()} is new: write it and save.`);
  };

  const failure =
    error ?? load.error ?? save.error ?? showDiff.error ?? runPreview.error ?? rebase.error ?? null;
  return (
    <>
      <p role="status" aria-live="polite" className="sr-only">
        {status}
      </p>
      {status ? (
        <p className="mb-3 rounded-md border border-ok/40 px-3 py-2 text-sm text-fg" aria-hidden>
          {status}
        </p>
      ) : null}
      <FormAlert error={failure} />

      <Card
        title="State"
        className="mb-4"
        actions={
          <>
            {authoring && draft.publish.action === "rebase" ? (
              <button type="button" className={secondaryButtonClass} onClick={() => rebase.mutate()}>
                Rebase onto live
              </button>
            ) : null}
            {open && canPublish ? (
              <PublishButton draft={draft} onPublish={() => setConfirm("publish")} />
            ) : null}
            {discardable ? (
              <button type="button" className={dangerButtonClass} onClick={() => setConfirm("discard")}>
                Discard
              </button>
            ) : null}
          </>
        }
      >
        <p className="text-sm">
          <Badge tone={STATUS_TONE[draft.status]}>{draft.status}</Badge> revision {draft.revision},{" "}
          {draft.base ? (
            <>
              based on <Mono>{draft.base.ref}</Mono>
              {draft.base_is_live ? " (live)" : " (no longer live)"}
            </>
          ) : (
            "the tenant's first config (no version was published before)"
          )}{" "}
          · mode <Mono>{draft.mode}</Mono>
        </p>
        {draft.origin ? <p className="mt-1 text-sm text-fg-muted">{originText(draft.origin)}</p> : null}
        {draft.description ? (
          <details className="mt-2" open={draft.origin !== null && draft.origin.source !== "upload"}>
            <summary className="text-xs text-fg-muted hover:text-fg">What this draft does</summary>
            <pre className="mt-1 whitespace-pre-wrap font-sans text-sm text-fg">{draft.description}</pre>
          </details>
        ) : null}
        {draft.mode === "git" && open ? (
          <p className="mt-2 text-sm text-fg-muted">
            This tenant&apos;s config comes from Git: commit the draft&apos;s files to the config repo.{" "}
            <a
              href={`/api/config/drafts/${encodeURIComponent(draft.id)}/archive`}
              className="font-medium text-fg underline"
              download
            >
              Download its tree as a zip
            </a>
          </p>
        ) : null}
        {draft.mode === "git" && open && draft.pull_requests ? (
          <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">
            {draft.pull_request ? (
              <span>
                Branch <Mono>{draft.pull_request.branch}</Mono> (revision {draft.pull_request.revision})
                {pullRequestLink(draft.pull_request) ? (
                  <>
                    {": "}
                    <ExternalLink href={pullRequestLink(draft.pull_request)!.href}>
                      {pullRequestLink(draft.pull_request)!.label}
                    </ExternalLink>
                  </>
                ) : (
                  ": open its pull request on your Git host"
                )}
                {draft.pull_request.error ? ` (${draft.pull_request.error})` : ""}
              </span>
            ) : null}
            {canPublish && draft.valid && draft.pull_request?.revision !== draft.revision ? (
              <button
                type="button"
                className={buttonClass}
                disabled={pullRequest.isPending}
                onClick={() => pullRequest.mutate()}
              >
                {draft.pull_request ? "Open a pull request for this revision" : "Open a pull request"}
              </button>
            ) : null}
          </div>
        ) : null}
        <FormAlert error={pullRequest.error} />
        {/* A publisher sees why Publish is off beside the button; everyone else reads it here. */}
        {open && (draft.publish.allowed || !canPublish) ? (
          <p className="mt-1 text-sm text-fg-muted">{publishHint(draft)}</p>
        ) : null}
        {open && approvalText(approvals) ? (
          <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">
            <span>{approvalText(approvals)}</span>
            {mayApprove ? (
              <button
                type="button"
                className={secondaryButtonClass}
                disabled={approve.isPending}
                onClick={() => approve.mutate()}
              >
                Approve revision {draft.revision}
              </button>
            ) : null}
            {mine ? (
              <button
                type="button"
                className={secondaryButtonClass}
                disabled={withdraw.isPending}
                onClick={() => withdraw.mutate()}
              >
                Withdraw my approval
              </button>
            ) : null}
          </div>
        ) : null}
        <FormAlert error={approve.error ?? withdraw.error} />
        {draft.issues.length ? (
          <ul className="mt-2 flex flex-col gap-1">
            {draft.issues.map((issue, i) => (
              <li
                key={i}
                className={cn("font-mono text-xs", issue.level === "warning" ? "text-warn" : "text-err")}
              >
                {issueText(issue)}
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-1 text-xs text-ok">The validator has no issues.</p>
        )}
      </Card>

      <div
        role="tablist"
        aria-label="Edit the draft"
        className="mb-3 flex gap-1 overflow-x-auto border-b border-line"
      >
        {DRAFT_TABS.map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="tab"
            id={`draft-tab-${id}`}
            aria-selected={tab === id}
            aria-controls={`draft-panel-${id}`}
            onClick={() => {
              setTab(id);
              // The diff loads when its tab opens; Refresh asks again.
              if (id === "diff" && !diff && !showDiff.isPending) showDiff.mutate();
            }}
            className={cn(
              "-mb-px shrink-0 whitespace-nowrap border-b-2 px-3 py-2 text-sm font-medium",
              tab === id ? "border-accent text-fg" : "border-transparent text-fg-muted hover:text-fg",
            )}
          >
            {label}
          </button>
        ))}
      </div>

      {tab === "tree" ? (
        <div role="tabpanel" id="draft-panel-tree" aria-labelledby="draft-tab-tree" className="mb-4">
          <Card
            title="Tree"
            description={
              editable
                ? "Nodes, repos, group bindings and settings; every change is written as YAML and validated"
                : "Read-only"
            }
          >
            <TreeEditor
              draft={draft}
              editable={editable}
              initialAdd={link?.add ?? null}
              onChanged={(next, message) => {
                setPath(null); // a file open in the Files tab may have changed
                changed(next, message);
              }}
              onDiff={() => {
                showDiff.mutate();
                setTab("diff");
              }}
              onPreview={(target) => {
                setNode(target);
                runPreview.mutate(target);
                setTab("preview");
              }}
            />
          </Card>
        </div>
      ) : null}

      {tab === "assets" ? (
        <div role="tabpanel" id="draft-panel-assets" aria-labelledby="draft-tab-assets" className="mb-4">
          <Card
            title="Assets"
            description={
              editable
                ? "Standards, skills, commands, subagents and MCP endpoints; every change is validated"
                : authoring
                  ? "Standards, skills, commands and subagents; every change is validated. MCP endpoints and which nodes use an asset are read-only"
                  : "Read-only"
            }
          >
            <AssetEditor
              draft={draft}
              editable={authoring}
              contentOnly={access === "content"}
              onChanged={(next, message) => {
                setPath(null); // a file open in the Files tab may have changed
                changed(next, message);
              }}
            />
          </Card>
        </div>
      ) : null}

      {tab === "policies" ? (
        <div role="tabpanel" id="draft-panel-policies" aria-labelledby="draft-tab-policies" className="mb-4">
          <Card
            title="Policies"
            description={
              editable
                ? "Rego bundles, their unit tests and sample events; every change is compiled and tested"
                : "Read-only; the tests and explain still run"
            }
          >
            <PolicyEditor
              draft={draft}
              editable={editable}
              nodes={nodes}
              onChanged={(next, message) => {
                setPath(null); // a file open in the Files tab may have changed
                changed(next, message);
              }}
            />
          </Card>
        </div>
      ) : null}

      {tab === "files" ? (
        <div
          role="tabpanel"
          id="draft-panel-files"
          aria-labelledby="draft-tab-files"
          className="mb-4 grid gap-4 lg:grid-cols-[18rem_1fr]"
        >
          <Card title="Files" description={draft.files ? `${draft.files.length} files` : "no longer stored"}>
            <ul className="flex max-h-[28rem] flex-col gap-0.5 overflow-y-auto">
              {(draft.files ?? []).map((f) => (
                <li key={f.path}>
                  <button
                    type="button"
                    onClick={() => load.mutate(f.path)}
                    aria-current={f.path === path ? "true" : undefined}
                    className={cn(
                      "w-full truncate rounded px-1 text-left font-mono text-xs hover:bg-bg-inset",
                      f.path === path && "bg-bg-inset font-medium",
                    )}
                  >
                    {f.path}
                  </button>
                </li>
              ))}
            </ul>
            {editable ? (
              <form onSubmit={addFile} className="mt-3 flex gap-2">
                <label htmlFor="new-file" className="sr-only">
                  New file path
                </label>
                <input
                  id="new-file"
                  placeholder="standards/new.md"
                  value={newPath}
                  onChange={(e) => setNewPath(e.target.value)}
                  className={inputClass}
                />
                <button type="submit" className={secondaryButtonClass}>
                  Add
                </button>
              </form>
            ) : null}
          </Card>

          <Card
            title={path ? <Mono>{path}</Mono> : "Editor"}
            description={editable ? "Saved files are validated at once" : "Read-only"}
            actions={
              path && editable ? (
                <>
                  <button
                    type="button"
                    className={buttonClass}
                    disabled={save.isPending}
                    onClick={() => save.mutate()}
                  >
                    Save
                  </button>
                  <button type="button" className={dangerButtonClass} onClick={() => setConfirm("delete")}>
                    Remove
                  </button>
                </>
              ) : null
            }
          >
            {path ? (
              <>
                <label htmlFor="file-text" className="sr-only">
                  Content of {path}
                </label>
                <textarea
                  id="file-text"
                  value={text}
                  readOnly={!editable}
                  spellCheck={false}
                  onChange={(e) => setText(e.target.value)}
                  className="h-[26rem] w-full rounded-md border border-line bg-bg-inset p-2 font-mono text-xs text-fg outline-none focus:border-accent"
                />
              </>
            ) : (
              <p className="text-sm text-fg-muted">Choose a file to read or change it.</p>
            )}
          </Card>
        </div>
      ) : null}

      {tab === "diff" ? (
        <div role="tabpanel" id="draft-panel-diff" aria-labelledby="draft-tab-diff" className="mb-4">
          <Card
            id="draft-diff"
            title="Diff against live"
            actions={
              <button type="button" className={secondaryButtonClass} onClick={() => showDiff.mutate()}>
                {diff ? "Refresh" : "Show the diff"}
              </button>
            }
          >
            {diff ? (
              <DiffView diff={diff} />
            ) : (
              <p className="text-sm text-fg-muted">Files, nodes, settings and assets.</p>
            )}
          </Card>
        </div>
      ) : null}

      {tab === "preview" ? (
        <div role="tabpanel" id="draft-panel-preview" aria-labelledby="draft-tab-preview" className="mb-4">
          <Card
            id="draft-preview"
            title="Preview"
            description="A node's effective profile with the draft next to live; nothing is published"
          >
            <form
              className="mb-3 grid gap-3 sm:grid-cols-[1fr_1fr_1fr_auto]"
              onSubmit={(e) => {
                e.preventDefault();
                runPreview.mutate(undefined);
              }}
            >
              <div>
                <label htmlFor="preview-node" className={labelClass}>
                  Node
                </label>
                <NodePicker id="preview-node" nodes={previewNodes} value={node} onChange={setNode} />
              </div>
              <div>
                <label htmlFor="preview-user" className={labelClass}>
                  As a user (e-mail, optional)
                </label>
                <input
                  id="preview-user"
                  value={user}
                  onChange={(e) => setUser(e.target.value)}
                  className={inputClass}
                />
              </div>
              <div>
                <label htmlFor="preview-command" className={labelClass}>
                  Explain a Bash command (optional)
                </label>
                <input
                  id="preview-command"
                  placeholder="pip install requests"
                  value={command}
                  onChange={(e) => setCommand(e.target.value)}
                  className={inputClass}
                />
              </div>
              <div className="flex items-start sm:pt-5">
                <button
                  type="submit"
                  className={secondaryButtonClass}
                  disabled={!node.trim() || runPreview.isPending}
                >
                  Preview
                </button>
              </div>
            </form>
            {preview ? <PreviewView preview={preview} /> : null}
          </Card>
        </div>
      ) : null}

      <Dialog
        open={confirm !== null}
        onClose={() => setConfirm(null)}
        title={
          confirm === "publish"
            ? "Publish this draft?"
            : confirm === "discard"
              ? "Discard this draft?"
              : `Remove ${path}?`
        }
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setConfirm(null)}>
              Cancel
            </button>
            {confirm === "publish" ? (
              <button
                type="button"
                className={buttonClass}
                disabled={publish.isPending}
                onClick={() => publish.mutate()}
              >
                {canary.length
                  ? `Stage on ${canary.length} node${canary.length === 1 ? "" : "s"}`
                  : "Publish"}
              </button>
            ) : (
              <button
                type="button"
                className={dangerButtonClass}
                disabled={discard.isPending || remove.isPending}
                onClick={() => (confirm === "discard" ? discard.mutate() : remove.mutate())}
              >
                {confirm === "discard" ? "Discard" : "Remove"}
              </button>
            )}
          </>
        }
      >
        <p>
          {confirm === "publish"
            ? canary.length
              ? "Only the nodes you picked, and everything below them, get the new profile at their next sync; promote it to every node or abort it on the Rollout page."
              : "Every developer gets the new profile at their next sync. Check the diff and a preview first; an earlier version can be rolled back."
            : confirm === "discard"
              ? "The draft is closed for good; its changes are not published."
              : "The file is removed from the draft (not from the live config)."}
        </p>
        {confirm === "publish" && canaryChoices(nodes).length ? (
          <div className="mt-3">
            <label htmlFor="publish-canary" className={labelClass}>
              Stage on these nodes first (optional)
            </label>
            <NodePicker
              id="publish-canary"
              multiple
              nodes={canaryChoices(nodes)}
              value={canary}
              onChange={setCanary}
              placeholder="Every node at once"
            />
          </div>
        ) : null}
        <FormAlert error={publish.error ?? discard.error ?? remove.error} />
      </Dialog>
    </>
  );
}

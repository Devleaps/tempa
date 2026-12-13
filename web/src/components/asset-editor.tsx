"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { createApiClient } from "@/lib/api";
import type {
  AssetKind,
  AssetKindInfo,
  AssetOperation,
  AssetsEdited,
  AssetSummary,
  ConfigDraft,
  DraftAsset,
  SettingsCatalogue,
  TreeEdited,
  TreeOperation,
} from "@/lib/api-types";
import {
  addToNodeOperation,
  assetActions,
  byKind,
  endpointForm,
  endpointOf,
  endpointProblem,
  frontmatterForm,
  frontmatterOf,
  frontmatterProblem,
  nodesWithout,
  skillFileProblem,
  usedByText,
  validAssetName,
  type AssetActions,
  type EndpointForm,
  type FrontmatterForm,
} from "@/lib/assets";
import { BFF_PREFIX } from "@/lib/bff";
import { AssetGroups, AssetIcon, MarkdownPreview } from "./asset-tables";
import { ConfirmDialog, Dialog } from "./dialog";
import { NodePicker } from "./node-picker";
import { FormAlert } from "./form-alert";
import { IssueList } from "./tree-tables";
import {
  Badge,
  Mono,
  buttonClass,
  cn,
  dangerButtonClass,
  inputClass,
  labelClass,
  secondaryButtonClass,
} from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });

type Selected = { kind: AssetKind; name: string };
type Panel = { kind: "create"; info: AssetKindInfo } | { kind: "rename" | "delete" | "add-to-node" };

const textareaClass =
  "w-full rounded-md border border-line bg-bg-elev p-2 font-mono text-xs text-fg outline-none focus:border-accent";

/**
 * The Assets tab of a draft (TEMPA-086): the standards, skills, commands, subagents and MCP endpoints with who
 * uses them, and an editor per asset: frontmatter fields and a Markdown body with a live preview, a skill's
 * other files, the MCP endpoint form; create, rename (the nodes that use it follow), delete and "add to
 * node" (the tree operation set_setting). Every change is an operation tempa-api writes and validates.
 */
export function AssetEditor({
  draft,
  editable,
  contentOnly = false,
  onChanged,
}: {
  draft: ConfigDraft;
  editable: boolean;
  /** Only the content kinds, never a node's settings (config.edit_content, TEMPA-280): see `assetActions`. */
  contentOnly?: boolean;
  onChanged: (next: ConfigDraft, message: string) => void;
}) {
  const queryClient = useQueryClient();
  const assets = useQuery({
    queryKey: ["draft-assets", draft.id, draft.revision],
    queryFn: () => api.draftAssets(draft.id),
  });
  const [selected, setSelected] = useState<Selected | null>(null);
  const [panel, setPanel] = useState<Panel | null>(null);
  const asset = useQuery({
    queryKey: ["draft-asset", draft.id, draft.revision, selected?.kind, selected?.name],
    queryFn: () => api.draftAsset(draft.id, selected!.kind, selected!.name),
    enabled: selected !== null,
  });

  const apply = useMutation({
    mutationFn: (operations: AssetOperation[]) => api.editDraftAssets(draft.id, operations, draft.revision),
    onSuccess: (next: AssetsEdited) => {
      queryClient.setQueryData(["draft-assets", draft.id, next.revision], next.assets);
      onChanged(next, next.applied.join("; "));
    },
  });
  const run = (operations: AssetOperation[], then?: () => void) =>
    apply.mutate(operations, { onSuccess: () => then?.() });
  const close = () => {
    apply.reset();
    setPanel(null);
  };

  if (assets.error) return <FormAlert error={assets.error} />;
  if (!assets.data) return <p className="text-sm text-fg-muted">Loading the assets…</p>;
  const data = assets.data;
  const info = selected ? data.kinds.find((k) => k.kind === selected.kind) : undefined;
  const summary = selected
    ? data.assets.find((a) => a.kind === selected.kind && a.name === selected.name)
    : undefined;
  const open = (a: AssetSummary) => {
    apply.reset();
    setSelected({ kind: a.kind, name: a.name });
  };

  return (
    <div className="grid gap-4 lg:grid-cols-[20rem_1fr]">
      <div className="flex flex-col gap-2">
        {data.references ? null : (
          <p className="rounded-md border border-warn/40 px-3 py-2 text-xs">
            tenant.yaml does not load, so who uses each asset is unknown: fix it in the Files tab.
          </p>
        )}
        <AssetGroups
          groups={byKind(data.kinds, data.assets)}
          selected={selected ? `${selected.kind}/${selected.name}/${summary?.pack ?? ""}` : null}
          onOpen={open}
          onCreate={editable ? (k) => setPanel({ kind: "create", info: k }) : undefined}
          canCreate={(kind) => assetActions(kind, 0, contentOnly).edit}
        />
      </div>

      <div className="min-w-0">
        {!selected || !info ? (
          <p className="text-sm text-fg-muted">
            Choose an asset to read or change it{editable ? ", or make a new one" : ""}.
          </p>
        ) : !summary ? (
          <p className="text-sm text-fg-muted">
            <Mono>{selected.name}</Mono> is no longer in the draft.
          </p>
        ) : asset.error ? (
          <FormAlert error={asset.error} />
        ) : !asset.data ? (
          <p className="text-sm text-fg-muted">Loading {selected.name}…</p>
        ) : (
          <AssetPanel
            key={`${selected.kind}/${selected.name}/${draft.revision}`}
            info={info}
            asset={asset.data}
            editable={editable && !asset.data.read_only}
            actions={assetActions(asset.data.kind, asset.data.used_by.length, contentOnly)}
            busy={apply.isPending}
            error={panel ? null : apply.error}
            run={run}
            onPanel={(kind) => {
              apply.reset();
              setPanel({ kind });
            }}
          />
        )}
      </div>

      <Dialog
        open={panel !== null}
        onClose={close}
        title={
          panel?.kind === "create"
            ? `New ${panel.info.label}`
            : panel?.kind === "rename"
              ? `Rename ${info?.label} ${selected?.name}`
              : panel?.kind === "delete"
                ? `Delete ${info?.label} ${selected?.name}?`
                : `Add ${selected?.name} to a node`
        }
      >
        <FormAlert error={apply.error} />
        {panel?.kind === "create" ? (
          <CreateForm
            info={panel.info}
            busy={apply.isPending}
            onCancel={close}
            onCreate={(op) =>
              run([op], () => {
                setPanel(null);
                setSelected({ kind: op.kind, name: op.name });
              })
            }
          />
        ) : null}
        {panel?.kind === "rename" && selected && info ? (
          <RenameForm
            info={info}
            name={selected.name}
            usedBy={summary?.used_by.length ?? 0}
            busy={apply.isPending}
            onCancel={close}
            onRename={(to) =>
              run([{ op: "rename_asset", kind: selected.kind, name: selected.name, to }], () => {
                setPanel(null);
                setSelected({ kind: selected.kind, name: to });
              })
            }
          />
        ) : null}
        {panel?.kind === "delete" && selected && summary ? (
          <DeleteForm
            asset={summary}
            busy={apply.isPending}
            onCancel={close}
            onDelete={(force) =>
              run([{ op: "delete_asset", kind: selected.kind, name: selected.name, force }], () => {
                setPanel(null);
                setSelected(null);
              })
            }
          />
        ) : null}
        {panel?.kind === "add-to-node" && selected && info ? (
          <AddToNode draft={draft} info={info} name={selected.name} onCancel={close} onChanged={onChanged} />
        ) : null}
      </Dialog>
    </div>
  );
}

/** One asset's editor: its state, then per kind the frontmatter and body, the skill's files or the MCP form. */
function AssetPanel({
  info,
  asset,
  editable: mayEdit,
  actions,
  busy,
  error,
  run,
  onPanel,
}: {
  info: AssetKindInfo;
  asset: DraftAsset;
  editable: boolean;
  actions: AssetActions;
  busy: boolean;
  error: unknown;
  run: (operations: AssetOperation[]) => void;
  onPanel: (kind: "rename" | "delete" | "add-to-node") => void;
}) {
  const used = usedByText(asset.used_by);
  const editable = mayEdit && actions.edit;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <AssetIcon kind={asset.kind} />
          <h3 className="font-semibold">
            {info.label} <Mono>{asset.name}</Mono>
          </h3>
          {asset.pack ? <Badge>library pack {asset.pack}</Badge> : null}
        </div>
        <p className="text-xs text-fg-muted">
          <Mono>{asset.path}</Mono> · {used ?? "not used by any node"}
        </p>
        {asset.read_only ? (
          <p className="text-xs text-fg-muted">
            Read-only: a library pack&apos;s files change only through a pack update. Add your own{" "}
            {info.label} under another name to change it.
          </p>
        ) : null}
        <IssueList issues={asset.issues} />
        {asset.error ? <p className="text-xs text-warn">{asset.error}</p> : null}
      </div>
      {editable && (actions.addToNode || actions.renameDelete) ? (
        <div className="flex flex-wrap gap-2">
          {actions.addToNode ? (
            <button type="button" className={secondaryButtonClass} onClick={() => onPanel("add-to-node")}>
              Add to a node
            </button>
          ) : null}
          {actions.renameDelete ? (
            <>
              <button type="button" className={secondaryButtonClass} onClick={() => onPanel("rename")}>
                Rename
              </button>
              <button type="button" className={dangerButtonClass} onClick={() => onPanel("delete")}>
                Delete
              </button>
            </>
          ) : null}
        </div>
      ) : null}
      {mayEdit && !actions.edit ? (
        <p className="text-xs text-fg-muted">Read-only for you: a platform owner changes MCP endpoints.</p>
      ) : mayEdit && !actions.addToNode ? (
        <p className="text-xs text-fg-muted">
          Which nodes use it is a platform owner&apos;s change
          {actions.renameDelete ? "" : ", and so is renaming or deleting it while a node uses it"}.
        </p>
      ) : null}
      <FormAlert error={error} />
      {asset.kind === "mcp" ? (
        <EndpointEditor
          initial={endpointForm(asset.endpoint)}
          editable={editable}
          busy={busy}
          onSave={(endpoint) => run([{ op: "put_asset", kind: "mcp", name: asset.name, endpoint }])}
        />
      ) : (
        <MarkdownEditor
          info={info}
          asset={asset}
          editable={editable}
          busy={busy}
          onSave={(frontmatter, body) =>
            run([{ op: "put_asset", kind: asset.kind, name: asset.name, frontmatter, body }])
          }
        />
      )}
      {asset.kind === "skill" ? (
        <SkillFiles
          asset={asset}
          editable={editable}
          busy={busy}
          onSave={(files) => run([{ op: "put_asset", kind: "skill", name: asset.name, files }])}
        />
      ) : null}
    </div>
  );
}

function FrontmatterFields({
  info,
  form,
  editable,
  onChange,
}: {
  info: AssetKindInfo;
  form: FrontmatterForm;
  editable: boolean;
  onChange: (form: FrontmatterForm) => void;
}) {
  const setField = (i: number, patch: Partial<{ key: string; value: string }>) =>
    onChange({ ...form, fields: form.fields.map((f, j) => (i === j ? { ...f, ...patch } : f)) });
  return (
    <fieldset className="flex flex-col gap-2 rounded-md border border-line p-3">
      <legend className="px-1 text-xs font-medium text-fg-muted">Frontmatter</legend>
      {info.required.includes("name") ? (
        <p className="text-xs text-fg-muted">
          <Mono>name</Mono> is the {info.label}&apos;s own name; Tempa keeps it in step.
        </p>
      ) : null}
      <div>
        <label htmlFor="asset-description" className={labelClass}>
          Description{info.required.includes("description") ? " (required)" : ""}
        </label>
        <textarea
          id="asset-description"
          value={form.description}
          maxLength={1024}
          readOnly={!editable}
          rows={2}
          onChange={(e) => onChange({ ...form, description: e.target.value })}
          className={cn(textareaClass, "font-sans text-sm")}
        />
      </div>
      {form.fields.map((field, i) => (
        <div key={i} className="grid gap-2 sm:grid-cols-[10rem_1fr_auto] sm:items-center">
          <label className="sr-only" htmlFor={`fm-key-${i}`}>
            Field {i + 1} name
          </label>
          <input
            id={`fm-key-${i}`}
            value={field.key}
            readOnly={!editable}
            spellCheck={false}
            onChange={(e) => setField(i, { key: e.target.value })}
            className={cn(inputClass, "font-mono text-xs")}
          />
          <label className="sr-only" htmlFor={`fm-value-${i}`}>
            Value of {field.key || `field ${i + 1}`}
          </label>
          <input
            id={`fm-value-${i}`}
            value={field.value}
            readOnly={!editable}
            onChange={(e) => setField(i, { value: e.target.value })}
            className={inputClass}
          />
          {editable ? (
            <button
              type="button"
              className="rounded p-1 text-fg-muted hover:text-err"
              aria-label={`Remove field ${field.key || i + 1}`}
              onClick={() => onChange({ ...form, fields: form.fields.filter((_, j) => j !== i) })}
            >
              <Trash2 className="size-4" aria-hidden />
            </button>
          ) : null}
        </div>
      ))}
      {Object.keys(form.kept).length ? (
        <p className="text-xs text-fg-muted">
          Kept as they are (not text; change them in the Files tab):{" "}
          {Object.keys(form.kept).map((k) => (
            <Mono key={k} className="mr-1">
              {k}
            </Mono>
          ))}
        </p>
      ) : null}
      {editable ? (
        <button
          type="button"
          className="self-start text-xs underline"
          onClick={() => onChange({ ...form, fields: [...form.fields, { key: "", value: "" }] })}
        >
          Add a field
        </button>
      ) : null}
    </fieldset>
  );
}

function MarkdownEditor({
  info,
  asset,
  editable,
  busy,
  onSave,
}: {
  info: AssetKindInfo;
  asset: DraftAsset;
  editable: boolean;
  busy: boolean;
  onSave: (frontmatter: Record<string, unknown>, body: string) => void;
}) {
  const [form, setForm] = useState(() => frontmatterForm(asset.kind, asset.frontmatter));
  const [body, setBody] = useState(asset.body ?? asset.content ?? "");
  const [problem, setProblem] = useState<string | null>(null);
  const broken = asset.frontmatter === null || asset.frontmatter === undefined;
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const found = frontmatterProblem(info, form);
    setProblem(found);
    if (!found) onSave(frontmatterOf(form), body);
  };
  return (
    <form onSubmit={submit} className="flex flex-col gap-3">
      {broken && editable ? (
        <p className="text-xs text-warn">
          The frontmatter does not parse: saving writes the fields below in its place.
        </p>
      ) : null}
      <FrontmatterFields info={info} form={form} editable={editable} onChange={setForm} />
      <div className="grid gap-3 xl:grid-cols-2">
        <div>
          <label htmlFor="asset-body" className={labelClass}>
            Body (Markdown, saved as written)
          </label>
          <textarea
            id="asset-body"
            value={body}
            readOnly={!editable}
            spellCheck={false}
            onChange={(e) => setBody(e.target.value)}
            className={cn(textareaClass, "h-[24rem]")}
          />
        </div>
        <div>
          <p className={labelClass} id="asset-preview-label">
            Preview
          </p>
          <div
            aria-labelledby="asset-preview-label"
            className="h-[24rem] overflow-y-auto rounded-md border border-line p-3"
          >
            <MarkdownPreview source={body} />
          </div>
        </div>
      </div>
      {problem ? (
        <p role="alert" className="text-xs text-err">
          {problem}
        </p>
      ) : null}
      {editable ? (
        <button type="submit" className={cn(buttonClass, "self-start")} disabled={busy}>
          Save {info.label}
        </button>
      ) : null}
    </form>
  );
}

function EndpointEditor({
  initial,
  editable,
  busy,
  onSave,
}: {
  initial: EndpointForm;
  editable: boolean;
  busy: boolean;
  onSave: (endpoint: ReturnType<typeof endpointOf>) => void;
}) {
  const [form, setForm] = useState(initial);
  const [problem, setProblem] = useState<string | null>(null);
  const set = (patch: Partial<EndpointForm>) => setForm((was) => ({ ...was, ...patch }));
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        const found = endpointProblem(form);
        setProblem(found);
        if (!found) onSave(endpointOf(form));
      }}
    >
      <EndpointFields form={form} editable={editable} set={set} />
      {problem ? (
        <p role="alert" className="text-xs text-err">
          {problem}
        </p>
      ) : null}
      {editable ? (
        <button type="submit" className={cn(buttonClass, "self-start")} disabled={busy}>
          Save MCP endpoint
        </button>
      ) : null}
    </form>
  );
}

function EndpointFields({
  form,
  editable,
  set,
}: {
  form: EndpointForm;
  editable: boolean;
  set: (patch: Partial<EndpointForm>) => void;
}) {
  return (
    <>
      <div>
        <label htmlFor="mcp-url" className={labelClass}>
          URL
        </label>
        <input
          id="mcp-url"
          value={form.url}
          readOnly={!editable}
          placeholder="https://mcp.example.com/mcp"
          spellCheck={false}
          onChange={(e) => set({ url: e.target.value })}
          className={cn(inputClass, "font-mono text-xs")}
        />
      </div>
      <div>
        <label htmlFor="mcp-auth" className={labelClass}>
          Auth
        </label>
        <select
          id="mcp-auth"
          value={form.auth}
          disabled={!editable}
          onChange={(e) => set({ auth: e.target.value as EndpointForm["auth"] })}
          className={inputClass}
        >
          <option value="tempa-device">
            tempa-device: Tempa&apos;s proxy calls with the organisation&apos;s shared credential
          </option>
          <option value="per-user">
            per-user: each developer signs in to the server once, through Tempa
          </option>
          <option value="none">none: no authentication</option>
        </select>
      </div>
      {form.auth === "per-user" ? (
        <div>
          <label htmlFor="mcp-scope" className={labelClass}>
            Scope (empty: read)
          </label>
          <input
            id="mcp-scope"
            value={form.scope}
            readOnly={!editable}
            placeholder="read"
            spellCheck={false}
            onChange={(e) => set({ scope: e.target.value })}
            className={cn(inputClass, "font-mono text-xs")}
          />
        </div>
      ) : null}
      <fieldset>
        <legend className={labelClass}>Tools an agent may call</legend>
        <label className="mb-1 flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={form.everyTool}
            disabled={!editable}
            onChange={(e) => set({ everyTool: e.target.checked })}
          />
          Every tool the server offers
        </label>
        {form.everyTool ? null : (
          <>
            <label htmlFor="mcp-tools" className="sr-only">
              Allowed tools, one per line
            </label>
            <textarea
              id="mcp-tools"
              value={form.tools}
              readOnly={!editable}
              placeholder={"search\nfetch"}
              spellCheck={false}
              rows={4}
              onChange={(e) => set({ tools: e.target.value })}
              className={textareaClass}
            />
            <p className="text-xs text-fg-subtle">One tool name per line; none: no tool at all.</p>
          </>
        )}
      </fieldset>
      <div>
        <label htmlFor="mcp-description" className={labelClass}>
          Description
        </label>
        <input
          id="mcp-description"
          value={form.description}
          readOnly={!editable}
          maxLength={1024}
          onChange={(e) => set({ description: e.target.value })}
          className={inputClass}
        />
      </div>
    </>
  );
}

/** A skill's other files: read, change, add and remove text files in its folder. */
function SkillFiles({
  asset,
  editable,
  busy,
  onSave,
}: {
  asset: DraftAsset;
  editable: boolean;
  busy: boolean;
  onSave: (files: Record<string, string | null>) => void;
}) {
  const [path, setPath] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [newPath, setNewPath] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const existing = asset.files.map((f) => f.path);
  const openFile = (file: string) => {
    const found = asset.files.find((f) => f.path === file);
    setPath(file);
    setText(found?.content ?? "");
    setProblem(
      found && found.content == null ? `${file} is binary or large: edit it in the Files tab.` : null,
    );
  };
  return (
    <section className="flex flex-col gap-2 border-t border-line pt-3" aria-labelledby="skill-files">
      <h4 id="skill-files" className="text-sm font-semibold">
        Files in <Mono>{asset.folder}/</Mono>
      </h4>
      {asset.files.length ? (
        <ul className="flex flex-col gap-1">
          {asset.files.map((file) => (
            <li key={file.path} className="flex flex-wrap items-center gap-2 text-xs">
              <button type="button" className="font-mono underline" onClick={() => openFile(file.path)}>
                {file.path}
              </button>
              <span className="text-fg-subtle">{file.size} bytes</span>
              {editable ? (
                <button
                  type="button"
                  className="text-err underline"
                  aria-label={`Remove ${file.path}`}
                  onClick={() => setRemoving(file.path)}
                >
                  Remove
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-fg-muted">Only SKILL.md.</p>
      )}
      {editable ? (
        <form
          className="flex flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            const found = skillFileProblem(newPath.trim(), existing);
            setProblem(found);
            if (found) return;
            setPath(newPath.trim());
            setText("");
            setNewPath("");
          }}
        >
          <label htmlFor="skill-new-file" className="sr-only">
            New file path in the skill&apos;s folder
          </label>
          <input
            id="skill-new-file"
            value={newPath}
            placeholder="reference/checklist.md"
            spellCheck={false}
            onChange={(e) => setNewPath(e.target.value)}
            className={cn(inputClass, "max-w-xs font-mono text-xs")}
          />
          <button type="submit" className={secondaryButtonClass}>
            <Plus className="size-4" aria-hidden /> Add a file
          </button>
        </form>
      ) : null}
      {problem ? (
        <p role="alert" className="text-xs text-err">
          {problem}
        </p>
      ) : null}
      {path ? (
        <div className="flex flex-col gap-2">
          <label htmlFor="skill-file-text" className={labelClass}>
            <Mono>{path}</Mono>
            {existing.includes(path) ? "" : " (new)"}
          </label>
          <textarea
            id="skill-file-text"
            value={text}
            readOnly={!editable}
            spellCheck={false}
            onChange={(e) => setText(e.target.value)}
            className={cn(textareaClass, "h-48")}
          />
          {editable ? (
            <div className="flex gap-2">
              <button
                type="button"
                className={buttonClass}
                disabled={busy}
                onClick={() => onSave({ [path]: text })}
              >
                Save {path}
              </button>
              <button type="button" className={secondaryButtonClass} onClick={() => setPath(null)}>
                Close
              </button>
            </div>
          ) : null}
        </div>
      ) : null}
      <ConfirmDialog
        open={removing !== null}
        title={`Remove ${removing ?? ""}?`}
        confirmLabel="Remove"
        busy={busy}
        onCancel={() => setRemoving(null)}
        onConfirm={() => {
          if (removing === null) return;
          setRemoving(null);
          if (path === removing) setPath(null);
          onSave({ [removing]: null });
        }}
      >
        <p>
          The file is removed from the skill in this draft (not from the live config until it is published).
        </p>
      </ConfirmDialog>
    </section>
  );
}

function NameInput({
  id,
  label,
  value,
  onChange,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  const problem = value && !validAssetName(value) ? "Lowercase letters, digits and hyphens only." : null;
  return (
    <div>
      <label htmlFor={id} className={labelClass}>
        {label}
      </label>
      <input
        id={id}
        value={value}
        spellCheck={false}
        maxLength={64}
        aria-invalid={problem ? true : undefined}
        aria-describedby={problem ? `${id}-problem` : undefined}
        onChange={(e) => onChange(e.target.value.trim())}
        className={cn(inputClass, "font-mono")}
      />
      {problem ? (
        <p id={`${id}-problem`} className="mt-1 text-xs text-err">
          {problem}
        </p>
      ) : null}
    </div>
  );
}

function CreateForm({
  info,
  busy,
  onCancel,
  onCreate,
}: {
  info: AssetKindInfo;
  busy: boolean;
  onCancel: () => void;
  onCreate: (op: Extract<AssetOperation, { op: "put_asset" }>) => void;
}) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [endpoint, setEndpoint] = useState(endpointForm(null));
  const [problem, setProblem] = useState<string | null>(null);
  const mcp = info.kind === "mcp";
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        const found = mcp
          ? endpointProblem(endpoint)
          : info.required.includes("description") && !description.trim()
            ? `A ${info.label} needs a description.`
            : null;
        setProblem(found);
        if (found) return;
        onCreate(
          mcp
            ? { op: "put_asset", kind: info.kind, name, create: true, endpoint: endpointOf(endpoint) }
            : {
                op: "put_asset",
                kind: info.kind,
                name,
                create: true,
                frontmatter: description.trim() ? { description: description.trim() } : {},
                body: "",
              },
        );
      }}
    >
      <p className="text-xs text-fg-muted">
        Written as <Mono>{info.layout}</Mono>; the name is also how node settings refer to it.
      </p>
      <NameInput id="create-name" label="Name" value={name} onChange={setName} />
      {mcp ? (
        <EndpointFields
          form={endpoint}
          editable
          set={(patch) => setEndpoint((was) => ({ ...was, ...patch }))}
        />
      ) : (
        <div>
          <label htmlFor="create-description" className={labelClass}>
            Description{info.required.includes("description") ? " (required)" : ""}
          </label>
          <input
            id="create-description"
            value={description}
            maxLength={1024}
            onChange={(e) => setDescription(e.target.value)}
            className={inputClass}
          />
        </div>
      )}
      {problem ? (
        <p role="alert" className="text-xs text-err">
          {problem}
        </p>
      ) : null}
      <div className="flex justify-end gap-2">
        <button type="button" className={secondaryButtonClass} onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" className={buttonClass} disabled={busy || !validAssetName(name)}>
          Create
        </button>
      </div>
    </form>
  );
}

function RenameForm({
  info,
  name,
  usedBy,
  busy,
  onCancel,
  onRename,
}: {
  info: AssetKindInfo;
  name: string;
  usedBy: number;
  busy: boolean;
  onCancel: () => void;
  onRename: (to: string) => void;
}) {
  const [to, setTo] = useState(name);
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        onRename(to);
      }}
    >
      <NameInput id="rename-to" label="New name" value={to} onChange={setTo} />
      <p className="text-xs text-fg-muted">
        {usedBy
          ? `The ${usedBy} node setting(s) that name it are changed in the same revision.`
          : "No node names it."}
        {info.kind === "mcp"
          ? " A tenant mcp_urls entry or mcp_credential secret for the old name does not move along."
          : ""}
      </p>
      <div className="flex justify-end gap-2">
        <button type="button" className={secondaryButtonClass} onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" className={buttonClass} disabled={busy || !validAssetName(to) || to === name}>
          Rename
        </button>
      </div>
    </form>
  );
}

function DeleteForm({
  asset,
  busy,
  onCancel,
  onDelete,
}: {
  asset: AssetSummary;
  busy: boolean;
  onCancel: () => void;
  onDelete: (force: boolean) => void;
}) {
  const [force, setForce] = useState(false);
  const used = usedByText(asset.used_by);
  return (
    <div className="flex flex-col gap-3">
      <p>
        {asset.folder ? "The skill's folder is" : "The file is"} removed from the draft (not from the live
        config until the draft is published).
      </p>
      {used ? (
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
          <span>Also take it out of the node settings that name it: {used}.</span>
        </label>
      ) : null}
      <div className="flex justify-end gap-2">
        <button type="button" className={secondaryButtonClass} onClick={onCancel}>
          Cancel
        </button>
        <button
          type="button"
          className={dangerButtonClass}
          disabled={busy || (!!used && !force)}
          onClick={() => onDelete(force)}
        >
          Delete
        </button>
      </div>
    </div>
  );
}

/** "Add to a node": the kind's list setting on a chosen node, through the tree operation set_setting. */
function AddToNode({
  draft,
  info,
  name,
  onCancel,
  onChanged,
}: {
  draft: ConfigDraft;
  info: AssetKindInfo;
  name: string;
  onCancel: () => void;
  onChanged: (next: ConfigDraft, message: string) => void;
}) {
  const queryClient = useQueryClient();
  const tree = useQuery({
    queryKey: ["draft-tree", draft.id, draft.revision],
    queryFn: () => api.draftTree(draft.id),
  });
  const catalogue = useQuery<SettingsCatalogue>({
    queryKey: ["settings-catalogue"],
    queryFn: () => api.settingsCatalogue(),
    staleTime: Infinity,
  });
  const [node, setNode] = useState("");
  const add = useMutation({
    mutationFn: (op: TreeOperation) => api.editDraftTree(draft.id, [op], draft.revision),
    onSuccess: (next: TreeEdited) => {
      queryClient.setQueryData(["draft-tree", draft.id, next.revision], next.tree);
      onCancel();
      onChanged(next, next.applied.join("; "));
    },
  });
  if (tree.error || catalogue.error) return <FormAlert error={tree.error ?? catalogue.error} />;
  if (!tree.data || !catalogue.data) return <p className="text-sm text-fg-muted">Loading the tree…</p>;
  const spec = catalogue.data.settings.find((s) => s.key === info.setting);
  const targets = nodesWithout(tree.data.nodes, info.setting, name);
  const chosen = targets.find((n) => n.id === node) ?? targets[0];
  if (!spec || !chosen) return <p className="text-sm">Every node adds {name} already.</p>;
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate(addToNodeOperation(chosen, spec, name));
      }}
    >
      <FormAlert error={add.error} />
      <div>
        <label htmlFor="add-to-node" className={labelClass}>
          Node: its <Mono>{info.setting}</Mono> setting adds {name}, with the mode it has (or{" "}
          {spec.default_mode})
        </label>
        <NodePicker id="add-to-node" nodes={targets} value={chosen.id} onChange={setNode} />
      </div>
      <p className="text-xs text-fg-muted">
        A level above may not allow it (a locked setting): the draft&apos;s issues then say so on the node.
      </p>
      <div className="flex justify-end gap-2">
        <button type="button" className={secondaryButtonClass} onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" className={buttonClass} disabled={add.isPending}>
          Add to {chosen.id}
        </button>
      </div>
    </form>
  );
}

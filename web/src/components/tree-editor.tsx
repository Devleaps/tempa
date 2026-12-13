"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";
import { createApiClient } from "@/lib/api";
import type {
  ConfigDraft,
  DraftTree,
  DraftTreeNode,
  GroupBindingEntry,
  NodeKindName,
  Role,
  SettingSpec,
  SettingsCatalogue,
  TreeEdited,
  TreeOperation,
} from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { ROLE_LABELS } from "@/lib/permissions";
import { KIND_LABELS } from "@/lib/tree";
import {
  childKinds,
  cleanGroups,
  deleteBlockers,
  effectiveSetting,
  enumChoices,
  itemsAbove,
  levelsAbove,
  moveTargets,
  nestTree,
  parseItems,
  settingForm,
  settingOperation,
  validNodeId,
  type SettingForm,
} from "@/lib/tree-editor";
import { ConfirmDialog, Dialog } from "./dialog";
import { NodePicker } from "./node-picker";
import { FormAlert } from "./form-alert";
import { IssueList, KindIcon, SettingRow, TreeRows } from "./tree-tables";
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

type Panel = { kind: "node" | "add" | "move" | "delete"; node: string; add?: NodeKindName | null };

const textareaClass =
  "min-h-[5rem] w-full rounded-md border border-line bg-bg-elev p-2 font-mono text-xs text-fg outline-none focus:border-accent";

/**
 * The Tree tab of a draft (TEMPA-085): the node tree, and per node a dialog with its name, repos, group
 * bindings and settings (with the mode, what the levels above allow and the effective value from the
 * draft's preview), plus add, move and delete. Every change is an operation tempa-api writes as YAML and
 * validates; the answer's issues show per node. `initialAdd` opens the add panel at once (the Tree page's
 * "Add a team" shortcut).
 */
export function TreeEditor({
  draft,
  editable,
  onChanged,
  onDiff,
  onPreview,
  initialAdd,
}: {
  draft: ConfigDraft;
  editable: boolean;
  onChanged: (next: ConfigDraft, message: string) => void;
  onDiff: () => void;
  onPreview: (node: string) => void;
  initialAdd?: { parent: string; kind: NodeKindName | null } | null;
}) {
  const queryClient = useQueryClient();
  const treeKey = ["draft-tree", draft.id, draft.revision];
  const tree = useQuery({ queryKey: treeKey, queryFn: () => api.draftTree(draft.id) });
  const catalogue = useQuery({
    queryKey: ["settings-catalogue"],
    queryFn: () => api.settingsCatalogue(),
    staleTime: Infinity,
  });
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(new Set());
  const [panel, setPanel] = useState<Panel | null>(
    editable && initialAdd ? { kind: "add", node: initialAdd.parent, add: initialAdd.kind } : null,
  );

  const apply = useMutation({
    mutationFn: (operations: TreeOperation[]) => api.editDraftTree(draft.id, operations, draft.revision),
    onSuccess: (next: TreeEdited) => {
      queryClient.setQueryData(["draft-tree", draft.id, next.revision], next.tree);
      onChanged(next, next.applied.join("; "));
    },
  });
  const run = (operations: TreeOperation[], close = false) =>
    apply.mutate(operations, { onSuccess: () => (close ? setPanel(null) : undefined) });

  if (tree.error || catalogue.error) return <FormAlert error={tree.error ?? catalogue.error} />;
  if (!tree.data || !catalogue.data) return <p className="text-sm text-fg-muted">Loading the tree…</p>;

  const data = tree.data;
  const items = nestTree(data.nodes);
  const expanded = new Set(data.nodes.map((n) => n.id).filter((id) => !collapsed.has(id)));
  const toggle = (id: string) =>
    setCollapsed((was) => {
      const next = new Set(was);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const selected = panel ? data.nodes.find((n) => n.id === panel.node) : undefined;
  const close = () => {
    apply.reset();
    setPanel(null);
  };

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        {editable ? (
          <button
            type="button"
            className={buttonClass}
            onClick={() => setPanel({ kind: "add", node: data.tenant })}
          >
            <Plus className="size-4" aria-hidden /> Add a node
          </button>
        ) : null}
        <button type="button" className={secondaryButtonClass} onClick={() => setCollapsed(new Set())}>
          Expand all
        </button>
        <button
          type="button"
          className={secondaryButtonClass}
          onClick={() => setCollapsed(new Set(data.nodes.filter((n) => n.children.length).map((n) => n.id)))}
        >
          Collapse all
        </button>
        <button type="button" className={secondaryButtonClass} onClick={onDiff}>
          Diff against live
        </button>
        {data.valid ? <Badge tone="ok">valid</Badge> : <Badge tone="err">has errors</Badge>}
      </div>
      {data.broken.length ? (
        <div className="rounded-md border border-warn/40 px-3 py-2 text-sm">
          <p>These node files do not load; fix them in the Files tab:</p>
          <ul className="mt-1 list-disc pl-5 font-mono text-xs">
            {data.broken.map((b) => (
              <li key={b.file}>
                {b.file}: {b.message}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <IssueList issues={data.issues} />
      <TreeRows
        items={items}
        expanded={expanded}
        onToggle={toggle}
        onOpen={(id) => setPanel({ kind: "node", node: id })}
      />

      <Dialog
        open={panel !== null}
        onClose={close}
        wide={panel?.kind === "node"}
        title={panelTitle(panel, selected)}
        description={selected ? <Mono>{selected.file}</Mono> : undefined}
      >
        <FormAlert error={apply.error} />
        {panel?.kind === "node" && selected ? (
          <NodePanel
            draft={draft}
            tree={data}
            node={selected}
            catalogue={catalogue.data}
            editable={editable}
            busy={apply.isPending}
            run={run}
            onPanel={(kind) => {
              apply.reset();
              setPanel({ kind, node: selected.id });
            }}
            onPreview={() => {
              close();
              onPreview(selected.id);
            }}
          />
        ) : null}
        {panel?.kind === "add" ? (
          <AddForm
            tree={data}
            parent={data.nodes.some((n) => n.id === panel.node) ? panel.node : data.tenant}
            kind={panel.add ?? null}
            busy={apply.isPending}
            onCancel={close}
            onAdd={(op) => run([op], true)}
          />
        ) : null}
        {panel?.kind === "move" && selected ? (
          <MoveForm
            tree={data}
            node={selected}
            busy={apply.isPending}
            onCancel={close}
            onMove={(parent) => run([{ op: "move_node", node: selected.id, parent }], true)}
          />
        ) : null}
        {panel?.kind === "delete" && selected ? (
          <DeleteForm
            tree={data}
            node={selected}
            busy={apply.isPending}
            onCancel={close}
            onDelete={(force) => run([{ op: "delete_node", node: selected.id, force }], true)}
          />
        ) : null}
      </Dialog>
    </div>
  );
}

function panelTitle(panel: Panel | null, node: DraftTreeNode | undefined): ReactNode {
  if (!panel) return "";
  const label = node ? `${KIND_LABELS[node.kind] ?? node.kind} ${node.name}` : panel.node;
  if (panel.kind === "add") return "Add a node";
  if (panel.kind === "move") return `Move ${label}`;
  if (panel.kind === "delete") return `Delete ${label}?`;
  return (
    <span className="inline-flex items-center gap-2">
      {node ? <KindIcon kind={node.kind} /> : null}
      {label}
    </span>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="border-t border-line pt-3">
      <h3 className="mb-2 text-sm font-semibold">{title}</h3>
      {children}
    </section>
  );
}

/** A node's dialog: its issues, name, repos, group bindings and settings, and the way to move or delete it. */
function NodePanel({
  draft,
  tree,
  node,
  catalogue,
  editable,
  busy,
  run,
  onPanel,
  onPreview,
}: {
  draft: ConfigDraft;
  tree: DraftTree;
  node: DraftTreeNode;
  catalogue: SettingsCatalogue;
  editable: boolean;
  busy: boolean;
  run: (operations: TreeOperation[]) => void;
  onPanel: (kind: "add" | "move" | "delete") => void;
  onPreview: () => void;
}) {
  const [name, setName] = useState(node.name);
  const [repos, setRepos] = useState(node.repos.join("\n"));
  const [groups, setGroups] = useState<GroupBindingEntry[]>(node.groups);
  const [editing, setEditing] = useState<string | null>(null);
  const [unsetting, setUnsetting] = useState<{ key: string; label: string } | null>(null);
  // The effective profile with the draft, for the inherited values and where they come from (the "why").
  const preview = useQuery({
    queryKey: ["draft-preview", draft.id, draft.revision, node.id],
    queryFn: () => api.previewDraft(draft.id, { node: node.id }),
    enabled: tree.valid,
  });
  const profile = preview.data?.draft?.profile ?? null;
  const tenant = node.kind === "tenant";

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
        <span>
          {KIND_LABELS[node.kind]} <Mono>{node.id}</Mono> · {node.path.join(" › ")}
        </span>
        {tree.default_node === node.id ? <Badge>the tenant&apos;s default node</Badge> : null}
      </div>
      <IssueList issues={node.issues} />
      <div className="flex flex-wrap gap-2">
        {editable && childKinds(node.kind).length ? (
          <button type="button" className={secondaryButtonClass} onClick={() => onPanel("add")}>
            Add a node below
          </button>
        ) : null}
        {editable && !tenant ? (
          <button type="button" className={secondaryButtonClass} onClick={() => onPanel("move")}>
            Move
          </button>
        ) : null}
        <button type="button" className={secondaryButtonClass} onClick={onPreview}>
          Preview this node
        </button>
        {editable && !tenant ? (
          <button type="button" className={dangerButtonClass} onClick={() => onPanel("delete")}>
            Delete
          </button>
        ) : null}
      </div>

      <Section title="Name">
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            run([{ op: "update_node", node: node.id, name: name.trim() }]);
          }}
        >
          <label htmlFor="node-name" className="sr-only">
            Name of {node.id}
          </label>
          <input
            id="node-name"
            value={name}
            maxLength={200}
            readOnly={!editable}
            onChange={(e) => setName(e.target.value)}
            className={inputClass}
          />
          {editable ? (
            <button type="submit" className={secondaryButtonClass} disabled={busy || !name.trim()}>
              Save
            </button>
          ) : null}
        </form>
        <p className="mt-1 text-xs text-fg-subtle">
          The id <Mono>{node.id}</Mono> stays: roles and the default node refer to it.
        </p>
      </Section>

      {!tenant ? (
        <Section title="Repos">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              run([{ op: "update_node", node: node.id, repos: parseItems(repos) }]);
            }}
          >
            <label htmlFor="node-repos" className={labelClass}>
              One per line: a git remote, host/org/name or dev.azure.com/org/project/_git/name (a repo belongs
              to one node)
            </label>
            <textarea
              id="node-repos"
              value={repos}
              readOnly={!editable}
              spellCheck={false}
              onChange={(e) => setRepos(e.target.value)}
              placeholder="github.com/Devleaps/shop"
              className={textareaClass}
            />
            {editable ? (
              <button type="submit" className={cn(secondaryButtonClass, "mt-2")} disabled={busy}>
                Save repos
              </button>
            ) : null}
          </form>
        </Section>
      ) : null}

      <Section title="Entra group bindings">
        <GroupsEditor groups={groups} roles={catalogue.roles} editable={editable} onChange={setGroups} />
        {editable ? (
          <button
            type="button"
            className={cn(secondaryButtonClass, "mt-2")}
            disabled={busy}
            onClick={() => run([{ op: "update_node", node: node.id, groups: cleanGroups(groups) }])}
          >
            Save group bindings
          </button>
        ) : null}
      </Section>

      <Section title="Settings">
        {!tree.valid ? (
          <p className="mb-2 text-xs text-fg-muted">
            The effective values show once the draft has no errors.
          </p>
        ) : preview.error ? (
          <FormAlert error={preview.error} />
        ) : null}
        {catalogue.settings.map((spec) => {
          const levels = levelsAbove(tree, node.id, spec);
          const own = node.settings[spec.key];
          return (
            <div key={spec.key}>
              <SettingRow
                spec={spec}
                setting={own}
                levels={levels}
                effective={profile ? effectiveSetting(spec, profile) : null}
                actions={
                  editable && editing !== spec.key ? (
                    <>
                      <button
                        type="button"
                        className="text-xs underline"
                        onClick={() => setEditing(spec.key)}
                        aria-label={`Change ${spec.label} on ${node.id}`}
                      >
                        {own ? "Change" : "Set here"}
                      </button>
                      {own ? (
                        <button
                          type="button"
                          className="text-xs text-err underline"
                          disabled={busy}
                          aria-label={`Remove ${spec.label} from ${node.id}`}
                          onClick={() => setUnsetting({ key: spec.key, label: spec.label })}
                        >
                          Remove here
                        </button>
                      ) : null}
                    </>
                  ) : null
                }
              />
              {editing === spec.key ? (
                <SettingEditor
                  spec={spec}
                  modes={catalogue.modes}
                  initial={settingForm(spec, own)}
                  assets={tree.assets[spec.item_kind ?? ""] ?? []}
                  removable={itemsAbove(levels)}
                  busy={busy}
                  onCancel={() => setEditing(null)}
                  onSave={(form) => {
                    const made = settingOperation(node.id, spec, form);
                    if ("error" in made) return made.error;
                    run([made.op]);
                    setEditing(null);
                    return null;
                  }}
                />
              ) : null}
            </div>
          );
        })}
      </Section>
      <ConfirmDialog
        open={unsetting !== null}
        title={`Remove ${unsetting?.label ?? ""} from ${node.name}?`}
        confirmLabel="Remove"
        busy={busy}
        onCancel={() => setUnsetting(null)}
        onConfirm={() => {
          if (!unsetting) return;
          run([{ op: "set_setting", node: node.id, key: unsetting.key, unset: true }]);
          setUnsetting(null);
        }}
      >
        <p>
          The node&apos;s own value goes from the draft; the node then inherits what the levels above set.
        </p>
      </ConfirmDialog>
    </div>
  );
}

function GroupsEditor({
  groups,
  roles,
  editable,
  onChange,
}: {
  groups: GroupBindingEntry[];
  roles: Role[];
  editable: boolean;
  onChange: (groups: GroupBindingEntry[]) => void;
}) {
  const set = (i: number, patch: Partial<GroupBindingEntry>) =>
    onChange(groups.map((g, j) => (i === j ? { ...g, ...patch } : g)));
  return (
    <div className="flex flex-col gap-2">
      {groups.length ? null : <p className="text-xs text-fg-muted">No Entra group is bound here.</p>}
      {groups.map((group, i) => (
        <div key={i} className="grid gap-2 sm:grid-cols-[1fr_11rem_auto_auto] sm:items-center">
          <label className="sr-only" htmlFor={`group-${i}`}>
            Entra group object id {i + 1}
          </label>
          <input
            id={`group-${i}`}
            value={group.id}
            readOnly={!editable}
            placeholder="Entra group object id"
            spellCheck={false}
            onChange={(e) => set(i, { id: e.target.value })}
            className={cn(inputClass, "font-mono text-xs")}
          />
          <label className="sr-only" htmlFor={`group-role-${i}`}>
            Role of group {i + 1}
          </label>
          <select
            id={`group-role-${i}`}
            value={group.role}
            disabled={!editable}
            onChange={(e) => set(i, { role: e.target.value as Role })}
            className={inputClass}
          >
            {roles.map((role) => (
              <option key={role} value={role}>
                {ROLE_LABELS[role] ?? role}
              </option>
            ))}
          </select>
          <label className="flex items-center gap-1 text-xs">
            <input
              type="checkbox"
              checked={!!group.default}
              disabled={!editable}
              onChange={(e) => set(i, { default: e.target.checked })}
            />
            default team
          </label>
          {editable ? (
            <button
              type="button"
              className="rounded p-1 text-fg-muted hover:text-err"
              aria-label={`Remove group binding ${i + 1}`}
              onClick={() => onChange(groups.filter((_, j) => j !== i))}
            >
              <Trash2 className="size-4" aria-hidden />
            </button>
          ) : null}
        </div>
      ))}
      {editable ? (
        <button
          type="button"
          className="self-start text-xs underline"
          onClick={() => onChange([...groups, { id: "", role: "developer" }])}
        >
          Add a group binding
        </button>
      ) : null}
    </div>
  );
}

function ItemPicker({
  legend,
  items,
  chosen,
  onChange,
  empty,
}: {
  legend: string;
  items: string[];
  chosen: string[];
  onChange: (items: string[]) => void;
  empty: string;
}) {
  const all = [...new Set([...items, ...chosen])].sort();
  return (
    <fieldset>
      <legend className={labelClass}>{legend}</legend>
      {all.length ? (
        <div className="flex max-h-40 flex-wrap gap-x-4 gap-y-1 overflow-y-auto">
          {all.map((item) => (
            <label key={item} className="flex items-center gap-1 font-mono text-xs">
              <input
                type="checkbox"
                checked={chosen.includes(item)}
                onChange={(e) =>
                  onChange(e.target.checked ? [...chosen, item] : chosen.filter((c) => c !== item))
                }
              />
              {item}
            </label>
          ))}
        </div>
      ) : (
        <p className="text-xs text-fg-muted">{empty}</p>
      )}
    </fieldset>
  );
}

/** The editor of one setting: a mode and the fields of its shape, driven by the catalogue. */
function SettingEditor({
  spec,
  modes,
  initial,
  assets,
  removable,
  busy,
  onCancel,
  onSave,
}: {
  spec: SettingSpec;
  modes: SettingsCatalogue["modes"];
  initial: SettingForm;
  assets: string[];
  removable: string[];
  busy: boolean;
  onCancel: () => void;
  onSave: (form: SettingForm) => string | null;
}) {
  const [form, setForm] = useState(initial);
  const [problem, setProblem] = useState<string | null>(null);
  const id = `setting-${spec.key}`;
  const set = (patch: Partial<SettingForm>) => setForm((was) => ({ ...was, ...patch }));
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setProblem(onSave(form));
  };
  return (
    <form
      onSubmit={submit}
      className="mb-3 flex flex-col gap-3 rounded-md border border-line bg-bg-inset p-3"
    >
      <p className="text-xs text-fg-muted">
        {spec.description} <Mono>{spec.docs}</Mono>
      </p>
      <div>
        <label htmlFor={`${id}-mode`} className={labelClass}>
          Mode
        </label>
        <select
          id={`${id}-mode`}
          value={form.mode}
          onChange={(e) => set({ mode: e.target.value as SettingForm["mode"] })}
          className={inputClass}
        >
          {spec.modes.map((mode) => (
            <option key={mode} value={mode}>
              {mode}: {modes[mode]}
            </option>
          ))}
        </select>
      </div>
      {spec.shape === "list" ? (
        <>
          <ItemPicker
            legend={`Add (${spec.item_kind ?? "items"} in this config)`}
            items={assets}
            chosen={form.add}
            onChange={(add) => set({ add })}
            empty="There are none in this config yet."
          />
          <ItemPicker
            legend="Remove (what a level above adds)"
            items={removable}
            chosen={form.remove}
            onChange={(remove) => set({ remove })}
            empty="No level above adds any."
          />
        </>
      ) : null}
      {spec.shape === "object"
        ? (["allow", "ask", "deny"] as const).map((field) => (
            <div key={field}>
              <label htmlFor={`${id}-${field}`} className={labelClass}>
                {field} rules, one per line (for example Bash(git push:*))
              </label>
              <textarea
                id={`${id}-${field}`}
                value={form[field]}
                spellCheck={false}
                onChange={(e) => set({ [field]: e.target.value })}
                className={textareaClass}
              />
            </div>
          ))
        : null}
      {spec.widget === "toggle" ? (
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={form.flag} onChange={(e) => set({ flag: e.target.checked })} />
          {spec.label}
        </label>
      ) : null}
      {spec.widget === "select" ? (
        <div>
          <label htmlFor={`${id}-value`} className={labelClass}>
            Value
          </label>
          <select
            id={`${id}-value`}
            value={form.text}
            onChange={(e) => set({ text: e.target.value })}
            className={inputClass}
          >
            {enumChoices(spec).map((choice) => (
              <option key={choice} value={choice}>
                {choice}
              </option>
            ))}
          </select>
        </div>
      ) : null}
      {spec.widget === "duration" ? (
        <div>
          <label htmlFor={`${id}-value`} className={labelClass}>
            Value: a duration such as 30s, 15m, 1h or 7d
          </label>
          <input
            id={`${id}-value`}
            value={form.text}
            onChange={(e) => set({ text: e.target.value })}
            className={inputClass}
          />
        </div>
      ) : null}
      {spec.widget === "json" ? (
        <div>
          <label htmlFor={`${id}-value`} className={labelClass}>
            {spec.shape === "entries"
              ? "Exceptions (a JSON list of {tool, command, waives, reason})"
              : "Value (JSON)"}
          </label>
          <textarea
            id={`${id}-value`}
            value={form.text}
            spellCheck={false}
            onChange={(e) => set({ text: e.target.value })}
            className={cn(textareaClass, "min-h-[8rem]")}
          />
        </div>
      ) : null}
      {problem ? (
        <p role="alert" className="text-xs text-err">
          {problem}
        </p>
      ) : null}
      <div className="flex gap-2">
        <button type="submit" className={buttonClass} disabled={busy}>
          Save {spec.label.toLowerCase()}
        </button>
        <button type="button" className={secondaryButtonClass} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function AddForm({
  tree,
  parent: initialParent,
  kind: initialKind,
  busy,
  onCancel,
  onAdd,
}: {
  tree: DraftTree;
  parent: string;
  /** The kind to start with when the parent allows it (a team, from the Tree page's shortcut). */
  kind: NodeKindName | null;
  busy: boolean;
  onCancel: () => void;
  onAdd: (op: TreeOperation) => void;
}) {
  const parents = tree.nodes.filter((n) => childKinds(n.kind).length);
  const [parent, setParent] = useState(initialParent);
  const parentKind: NodeKindName = tree.nodes.find((n) => n.id === parent)?.kind ?? "tenant";
  const kinds = childKinds(parentKind);
  const [kind, setKind] = useState(kinds.find((k) => k === initialKind) ?? kinds[0] ?? "team");
  const [id, setId] = useState("");
  const [name, setName] = useState("");
  const chosenKind = kinds.includes(kind) ? kind : (kinds[0] ?? "team");
  const idProblem = id && !validNodeId(id) ? "Lowercase letters, digits and hyphens only." : null;
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        onAdd({
          op: "add_node",
          id,
          kind: chosenKind,
          parent,
          ...(name.trim() ? { name: name.trim() } : {}),
        });
      }}
    >
      <div>
        <label htmlFor="add-parent" className={labelClass}>
          Under
        </label>
        <NodePicker id="add-parent" nodes={parents} value={parent} onChange={setParent} />
      </div>
      <div>
        <label htmlFor="add-kind" className={labelClass}>
          Kind (tenant › opco › department › team › project; a level may be skipped)
        </label>
        <select
          id="add-kind"
          value={chosenKind}
          onChange={(e) => setKind(e.target.value as typeof kind)}
          className={inputClass}
        >
          {kinds.map((k) => (
            <option key={k} value={k}>
              {KIND_LABELS[k]}
            </option>
          ))}
        </select>
      </div>
      <div>
        <label htmlFor="add-id" className={labelClass}>
          Id (unique in the tenant; it cannot change later)
        </label>
        <input
          id="add-id"
          value={id}
          placeholder="team-web"
          spellCheck={false}
          aria-invalid={idProblem ? true : undefined}
          aria-describedby={idProblem ? "add-id-problem" : undefined}
          onChange={(e) => setId(e.target.value.trim())}
          className={cn(inputClass, "font-mono")}
        />
        {idProblem ? (
          <p id="add-id-problem" className="mt-1 text-xs text-err">
            {idProblem}
          </p>
        ) : null}
      </div>
      <div>
        <label htmlFor="add-name" className={labelClass}>
          Name
        </label>
        <input
          id="add-name"
          value={name}
          maxLength={200}
          placeholder="Web"
          onChange={(e) => setName(e.target.value)}
          className={inputClass}
        />
      </div>
      <div className="flex justify-end gap-2">
        <button type="button" className={secondaryButtonClass} onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" className={buttonClass} disabled={busy || !id || !!idProblem}>
          Add
        </button>
      </div>
    </form>
  );
}

function MoveForm({
  tree,
  node,
  busy,
  onCancel,
  onMove,
}: {
  tree: DraftTree;
  node: DraftTreeNode;
  busy: boolean;
  onCancel: () => void;
  onMove: (parent: string) => void;
}) {
  const targets = moveTargets(tree.nodes, node.id);
  const [parent, setParent] = useState(targets[0]?.id ?? "");
  if (!targets.length) {
    return <p className="text-sm">There is no other place this {KIND_LABELS[node.kind]} can go.</p>;
  }
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        onMove(parent);
      }}
    >
      <div>
        <label htmlFor="move-parent" className={labelClass}>
          New parent (its subtree moves along)
        </label>
        <NodePicker id="move-parent" nodes={targets} value={parent} onChange={setParent} />
      </div>
      <div className="flex justify-end gap-2">
        <button type="button" className={secondaryButtonClass} onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" className={buttonClass} disabled={busy || !parent}>
          Move
        </button>
      </div>
    </form>
  );
}

function DeleteForm({
  tree,
  node,
  busy,
  onCancel,
  onDelete,
}: {
  tree: DraftTree;
  node: DraftTreeNode;
  busy: boolean;
  onCancel: () => void;
  onDelete: (force: boolean) => void;
}) {
  const blockers = deleteBlockers(tree.nodes, node.id);
  const [force, setForce] = useState(false);
  return (
    <div className="flex flex-col gap-3">
      <p>
        The node&apos;s folder is removed from the draft (not from the live config until the draft is
        published).
      </p>
      {blockers ? (
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
          <span>
            Also delete the {blockers.below} node(s) below it and its {blockers.repos} repo(s): its whole
            subtree goes.
          </span>
        </label>
      ) : null}
      <div className="flex justify-end gap-2">
        <button type="button" className={secondaryButtonClass} onClick={onCancel}>
          Cancel
        </button>
        <button
          type="button"
          className={dangerButtonClass}
          disabled={busy || (!!blockers && !force)}
          onClick={() => onDelete(force)}
        >
          Delete
        </button>
      </div>
    </div>
  );
}

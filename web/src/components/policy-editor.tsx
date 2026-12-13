"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { createApiClient } from "@/lib/api";
import type {
  ConfigDraft,
  PoliciesEdited,
  PolicyBundleSummary,
  PolicyFile,
  PolicyOperation,
  PolicySample,
  PolicyTestRun,
  SampleExpect,
} from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import {
  FILE_KIND_LABEL,
  bundleUsedBy,
  lineMarkers,
  policyFileKind,
  sampleFromCommand,
  sampleToSave,
  sortedBundles,
  validBundleName,
  validPolicyFile,
} from "@/lib/policies";
import { Dialog } from "./dialog";
import { NodePicker, type PickerNode } from "./node-picker";
import { FormAlert } from "./form-alert";
import {
  BundleList,
  CodeEditor,
  PolicyFileIcon,
  SampleTable,
  TraceView,
  UnitTestTable,
} from "./policy-tables";
import { IssueList } from "./tree-tables";
import {
  Badge,
  Card,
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

type Panel = "create" | "rename" | "delete" | "new-file" | "delete-file";
type Run = (operations: PolicyOperation[], then?: (next: PoliciesEdited) => void) => void;
const EXPECTS: SampleExpect[] = ["allow", "ask", "deny", "guidance", "defer"];

/**
 * The Policies tab of a draft (TEMPA-087): the policy bundles with who uses them, an editor per file (rule
 * files, `*_test.rego` unit tests, `samples.yaml`) with line numbers and the validator's issues on their
 * lines, create/rename/delete (the nodes' `policies` settings follow), a test panel (the Rego unit tests and
 * sample events on the draft next to live; a command tried there can be kept in samples.yaml) and an explain
 * panel (one event, its decision trace on the draft and on live). Every change is an operation tempa-api
 * writes and validates; library pack bundles are read-only.
 */
export function PolicyEditor({
  draft,
  editable,
  nodes,
  onChanged,
}: {
  draft: ConfigDraft;
  editable: boolean;
  nodes: readonly PickerNode[];
  onChanged: (next: ConfigDraft, message: string) => void;
}) {
  const queryClient = useQueryClient();
  const policies = useQuery({
    queryKey: ["draft-policies", draft.id, draft.revision],
    queryFn: () => api.draftPolicies(draft.id),
  });
  const [selected, setSelected] = useState<string | null>(null);
  const [file, setFile] = useState<string | null>(null);
  const [panel, setPanel] = useState<Panel | null>(null);

  const apply = useMutation({
    mutationFn: (operations: PolicyOperation[]) =>
      api.editDraftPolicies(draft.id, operations, draft.revision),
    onSuccess: (next: PoliciesEdited) => {
      queryClient.setQueryData(["draft-policies", draft.id, next.revision], next.policies);
      onChanged(next, next.applied.join("; "));
    },
  });
  const run: Run = (operations, then) => apply.mutate(operations, { onSuccess: (next) => then?.(next) });
  const close = () => {
    apply.reset();
    setPanel(null);
  };

  if (policies.error) return <FormAlert error={policies.error} />;
  if (!policies.data) return <p className="text-sm text-fg-muted">Loading the policy bundles…</p>;
  const data = policies.data;
  const bundles = sortedBundles(data.bundles);
  const bundle = bundles.find((b) => `${b.name}/${b.pack ?? ""}` === selected);
  const own = bundle && !bundle.read_only ? bundle : undefined;
  const open = (b: PolicyBundleSummary) => {
    apply.reset();
    setSelected(`${b.name}/${b.pack ?? ""}`);
    setFile(b.files.find((f) => f.kind === "rule")?.file ?? b.files[0]?.file ?? null);
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-4 lg:grid-cols-[18rem_1fr]">
        <div className="flex flex-col gap-2">
          {data.references ? null : (
            <p className="rounded-md border border-warn/40 px-3 py-2 text-xs">
              tenant.yaml does not load, so who uses each bundle is unknown: fix it in the Files tab.
            </p>
          )}
          <BundleList
            bundles={bundles}
            selected={selected}
            onOpen={open}
            onCreate={editable ? () => setPanel("create") : undefined}
          />
          <IssueList issues={data.issues} />
        </div>
        <div className="min-w-0">
          {!bundle ? (
            <p className="text-sm text-fg-muted">
              Choose a bundle to read, change or test it{editable ? ", or make a new one" : ""}.
            </p>
          ) : (
            <BundlePanel
              key={`${selected}/${draft.revision}`}
              draft={draft}
              bundle={bundle}
              file={file}
              editable={editable && !bundle.read_only}
              busy={apply.isPending}
              error={panel ? null : apply.error}
              run={run}
              onFile={setFile}
              onPanel={(next) => {
                apply.reset();
                setPanel(next);
              }}
            />
          )}
        </div>
      </div>

      <TestPanel
        draft={draft}
        bundle={bundle?.name ?? null}
        nodes={nodes}
        onKeep={
          own && editable
            ? (sample) => run([{ op: "put_sample", bundle: own.name, sample }], () => setFile("samples.yaml"))
            : undefined
        }
      />
      <ExplainPanel draft={draft} bundle={bundle?.name ?? null} nodes={nodes} />

      <Dialog
        open={panel !== null}
        onClose={close}
        title={
          panel === "create"
            ? "New policy bundle"
            : panel === "rename"
              ? `Rename bundle ${bundle?.name}`
              : panel === "delete"
                ? `Delete bundle ${bundle?.name}?`
                : panel === "new-file"
                  ? `New file in ${bundle?.name}`
                  : `Delete ${file}?`
        }
      >
        <FormAlert error={apply.error} />
        {panel === "create" ? (
          <NameForm
            label="Name"
            action="Create"
            hint="The name is the Rego package; the bundle starts with one rule file."
            initial=""
            busy={apply.isPending}
            onCancel={close}
            onSubmit={(name) =>
              run([{ op: "create_bundle", name }], () => {
                setPanel(null);
                setSelected(`${name}/`);
                setFile(`${name}.rego`);
              })
            }
          />
        ) : null}
        {panel === "rename" && own ? (
          <NameForm
            label="New name"
            action="Rename"
            hint={
              own.used_by.length
                ? `Its package and the ${own.used_by.length} node setting(s) that name it change in the same revision.`
                : "Its package changes with it; no node names it."
            }
            initial={own.name}
            busy={apply.isPending}
            onCancel={close}
            onSubmit={(to) =>
              run([{ op: "rename_bundle", name: own.name, to }], () => {
                setPanel(null);
                setSelected(`${to}/`);
                setFile(null);
              })
            }
          />
        ) : null}
        {panel === "delete" && own ? (
          <DeleteBundleForm
            bundle={own}
            busy={apply.isPending}
            onCancel={close}
            onDelete={(force) =>
              run([{ op: "delete_bundle", name: own.name, force }], () => {
                setPanel(null);
                setSelected(null);
              })
            }
          />
        ) : null}
        {panel === "new-file" && own ? (
          <NewFileForm
            bundle={own}
            busy={apply.isPending}
            onCancel={close}
            onCreate={(name) =>
              run(
                [{ op: "put_policy_file", bundle: own.name, file: name, content: null, create: true }],
                () => {
                  setPanel(null);
                  setFile(name);
                },
              )
            }
          />
        ) : null}
        {panel === "delete-file" && own && file ? (
          <div className="flex flex-col gap-3">
            <p>
              <Mono>{`${own.folder}/${file}`}</Mono> is removed from the draft.
            </p>
            <div className="flex justify-end gap-2">
              <button type="button" className={secondaryButtonClass} onClick={close}>
                Cancel
              </button>
              <button
                type="button"
                className={dangerButtonClass}
                disabled={apply.isPending}
                onClick={() =>
                  run([{ op: "delete_policy_file", bundle: own.name, file }], () => {
                    setPanel(null);
                    setFile(null);
                  })
                }
              >
                Delete
              </button>
            </div>
          </div>
        ) : null}
      </Dialog>
    </div>
  );
}

/** One bundle: its state and actions, its files, and the open file's editor. */
function BundlePanel({
  draft,
  bundle,
  file,
  editable,
  busy,
  error,
  run,
  onFile,
  onPanel,
}: {
  draft: ConfigDraft;
  bundle: PolicyBundleSummary;
  file: string | null;
  editable: boolean;
  busy: boolean;
  error: unknown;
  run: Run;
  onFile: (file: string) => void;
  onPanel: (panel: Panel) => void;
}) {
  const used = bundleUsedBy(bundle.used_by);
  const known = file && bundle.files.some((f) => f.file === file) ? file : null;
  const content = useQuery({
    queryKey: ["draft-policy-file", draft.id, draft.revision, bundle.name, known],
    queryFn: () => api.draftPolicyFile(draft.id, bundle.name, known!),
    enabled: known !== null,
  });
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="font-semibold">
            Bundle <Mono>{bundle.name}</Mono>
          </h3>
          {bundle.pack ? <Badge>library pack {bundle.pack}</Badge> : null}
        </div>
        <p className="text-xs text-fg-muted">
          <Mono>{bundle.folder}/</Mono> · {used ?? "not used by any node"}
        </p>
        {bundle.read_only ? (
          <p className="text-xs text-fg-muted">
            Read-only: a library pack&apos;s files change only through a pack update. Add your own bundle
            under another name to change it.
          </p>
        ) : null}
      </div>
      {editable ? (
        <div className="flex flex-wrap gap-2">
          <button type="button" className={secondaryButtonClass} onClick={() => onPanel("new-file")}>
            New file
          </button>
          <button type="button" className={secondaryButtonClass} onClick={() => onPanel("rename")}>
            Rename
          </button>
          <button type="button" className={dangerButtonClass} onClick={() => onPanel("delete")}>
            Delete
          </button>
        </div>
      ) : null}
      <FormAlert error={error} />
      <div role="tablist" aria-label={`Files of ${bundle.name}`} className="flex flex-wrap gap-1">
        {bundle.files.map((f) => (
          <button
            key={f.file}
            type="button"
            role="tab"
            aria-selected={known === f.file}
            onClick={() => onFile(f.file)}
            title={FILE_KIND_LABEL[f.kind]}
            className={cn(
              "inline-flex items-center gap-1 rounded-md border px-2 py-1 font-mono text-xs",
              known === f.file ? "border-accent text-fg" : "border-line text-fg-muted hover:text-fg",
              bundle.issues.some((i) => i.file === f.path && i.level !== "warning") && "text-err",
            )}
          >
            <PolicyFileIcon kind={f.kind} />
            {f.file}
          </button>
        ))}
      </div>
      {!known ? (
        <p className="text-sm text-fg-muted">Choose a file.</p>
      ) : content.error ? (
        <FormAlert error={content.error} />
      ) : !content.data ? (
        <p className="text-sm text-fg-muted">Loading {known}…</p>
      ) : (
        <FileEditor
          key={`${known}/${draft.revision}`}
          policyFile={content.data}
          editable={editable}
          busy={busy}
          onSave={(text) => run([{ op: "put_policy_file", bundle: bundle.name, file: known, content: text }])}
          onDelete={() => onPanel("delete-file")}
        />
      )}
    </div>
  );
}

function FileEditor({
  policyFile,
  editable,
  busy,
  onSave,
  onDelete,
}: {
  policyFile: PolicyFile;
  editable: boolean;
  busy: boolean;
  onSave: (text: string) => void;
  onDelete: () => void;
}) {
  const [text, setText] = useState(policyFile.content ?? "");
  if (policyFile.content === null)
    return (
      <p className="text-sm text-warn">
        <Mono>{policyFile.path}</Mono> is not UTF-8 text or too large to edit here: use the Files tab.
      </p>
    );
  const dirty = text !== policyFile.content;
  return (
    <div className="flex flex-col gap-2">
      <p className="text-xs text-fg-muted">
        {FILE_KIND_LABEL[policyFile.kind]} · <Mono>{policyFile.path}</Mono>
        {policyFile.kind === "samples"
          ? " · run on every change; a failing sample is a warning on its line"
          : ""}
      </p>
      <CodeEditor
        id="policy-file-text"
        label={`Content of ${policyFile.path}`}
        value={text}
        onChange={setText}
        readOnly={!editable}
        markers={lineMarkers(policyFile.issues, policyFile.path)}
      />
      <IssueList issues={policyFile.issues} />
      {editable ? (
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className={buttonClass}
            disabled={busy || !dirty}
            onClick={() => onSave(text)}
          >
            Save
          </button>
          <button
            type="button"
            className={secondaryButtonClass}
            disabled={!dirty}
            onClick={() => setText(policyFile.content ?? "")}
          >
            Undo changes
          </button>
          <button type="button" className={dangerButtonClass} onClick={onDelete}>
            Delete file
          </button>
        </div>
      ) : null}
    </div>
  );
}

function NodeSelect({
  id,
  nodes,
  value,
  onChange,
}: {
  id: string;
  nodes: readonly PickerNode[];
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <div>
      <label htmlFor={id} className={labelClass}>
        Node
      </label>
      <NodePicker
        id={id}
        nodes={nodes}
        value={value}
        onChange={onChange}
        emptyOption={{ label: "The bundle's node (the first that adds it)" }}
      />
    </div>
  );
}

/**
 * The test runner: the bundle's (or every bundle's) Rego unit tests and samples.yaml, and commands tried
 * here, on the draft next to live.
 */
function TestPanel({
  draft,
  bundle,
  nodes,
  onKeep,
}: {
  draft: ConfigDraft;
  bundle: string | null;
  nodes: readonly PickerNode[];
  onKeep?: (sample: PolicySample) => void;
}) {
  const [node, setNode] = useState("");
  const [command, setCommand] = useState("");
  const [expect, setExpect] = useState<SampleExpect | "">("");
  const [tried, setTried] = useState<PolicySample[]>([]);
  const [result, setResult] = useState<PolicyTestRun | null>(null);
  const test = useMutation({
    mutationFn: (samples: PolicySample[]) =>
      api.testDraftPolicies(draft.id, { bundle, node: node || null, samples }),
    onSuccess: setResult,
  });
  const scope = bundle ? <Mono>{bundle}</Mono> : "every bundle";
  return (
    <Card
      title="Test"
      description={
        <>
          Rego unit tests and sample events of {scope}, with the real engine against a node&apos;s profile, on
          the draft next to live
        </>
      }
      actions={
        <button
          type="button"
          className={buttonClass}
          disabled={test.isPending}
          onClick={() => test.mutate(tried)}
        >
          {test.isPending ? "Running…" : "Run tests"}
        </button>
      }
    >
      <form
        className="mb-3 grid gap-3 sm:grid-cols-[1fr_2fr_8rem_auto]"
        onSubmit={(e) => {
          e.preventDefault();
          if (!command.trim()) return;
          const next = [
            ...tried,
            sampleFromCommand(
              command,
              tried.map((s) => s.name),
              expect || undefined,
            ),
          ];
          setTried(next);
          setCommand("");
          test.mutate(next);
        }}
      >
        <NodeSelect id="test-node" nodes={nodes} value={node} onChange={setNode} />
        <div>
          <label htmlFor="test-command" className={labelClass}>
            Try a shell command
          </label>
          <input
            id="test-command"
            value={command}
            spellCheck={false}
            placeholder="git push --force origin main"
            onChange={(e) => setCommand(e.target.value)}
            className={cn(inputClass, "font-mono")}
          />
        </div>
        <div>
          <label htmlFor="test-expect" className={labelClass}>
            Should get
          </label>
          <select
            id="test-expect"
            value={expect}
            onChange={(e) => setExpect(e.target.value as SampleExpect | "")}
            className={inputClass}
          >
            <option value="">anything</option>
            {EXPECTS.map((x) => (
              <option key={x} value={x}>
                {x}
              </option>
            ))}
          </select>
        </div>
        <div className="flex items-end">
          <button type="submit" className={secondaryButtonClass} disabled={test.isPending || !command.trim()}>
            Try
          </button>
        </div>
      </form>
      <FormAlert error={test.error} />
      {result ? (
        <div className="flex flex-col gap-4">
          {result.revision !== draft.revision ? (
            <p className="text-xs text-warn">
              These results are of revision {result.revision}; the draft is at {draft.revision}. Run again.
            </p>
          ) : null}
          {result.unit_tests ? (
            <section aria-label="Unit tests" className="flex flex-col gap-2">
              <h3 className="text-sm font-semibold">Unit tests</h3>
              <UnitTestTable run={result.unit_tests} />
            </section>
          ) : null}
          <section aria-label="Sample events" className="flex flex-col gap-2">
            <h3 className="text-sm font-semibold">
              Sample events{" "}
              <span className="text-xs font-normal text-fg-muted">
                {result.summary.samples.passed} passed, {result.summary.samples.failed} failed,{" "}
                {result.summary.samples.changed} differ from live
                {result.live ? ` (${result.live.ref})` : " (nothing is live)"}
              </span>
            </h3>
            <IssueList issues={result.issues} />
            <SampleTable
              results={result.samples}
              onKeep={onKeep ? (r) => onKeep(sampleToSave(r)) : undefined}
            />
          </section>
        </div>
      ) : (
        <p className="text-sm text-fg-muted">
          Run the tests, or try a command: it runs with the bundle&apos;s samples.yaml and can be kept there.
        </p>
      )}
    </Card>
  );
}

/** One event and how its decision comes about, on the draft and on live. */
function ExplainPanel({
  draft,
  bundle,
  nodes,
}: {
  draft: ConfigDraft;
  bundle: string | null;
  nodes: readonly PickerNode[];
}) {
  const [node, setNode] = useState("");
  const [shell, setShell] = useState(true);
  const [command, setCommand] = useState("");
  const [tool, setTool] = useState("");
  const [type, setType] = useState<"tool.pre" | "tool.post">("tool.pre");
  const [input, setInput] = useState("{}");
  const [problem, setProblem] = useState<string | null>(null);
  const [result, setResult] = useState<PolicyTestRun | null>(null);
  const explain = useMutation({
    mutationFn: (sample: PolicySample) =>
      api.testDraftPolicies(draft.id, {
        bundle,
        node: node || null,
        samples: [sample],
        unit_tests: false,
        saved_samples: false,
        trace: true,
      }),
    onSuccess: setResult,
  });
  const submit = () => {
    if (shell) {
      if (!command.trim()) return;
      explain.mutate({ name: "explain", command: command.trim() });
      return;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(input || "{}");
    } catch {
      parsed = null;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      setProblem('The input is a JSON object, for example {"file_path": "/workspace/app.py"}.');
      return;
    }
    setProblem(null);
    if (!tool.trim()) return;
    explain.mutate({ name: "explain", tool: tool.trim(), type, input: parsed as Record<string, unknown> });
  };
  const [one] = result?.samples ?? [];
  return (
    <Card
      title="Explain"
      description="One event: its decision on the draft and on live, and how it comes about"
    >
      <form
        className="mb-3 flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <div className="grid gap-3 sm:grid-cols-[1fr_12rem]">
          <NodeSelect id="explain-node" nodes={nodes} value={node} onChange={setNode} />
          <div>
            <label htmlFor="explain-what" className={labelClass}>
              Event
            </label>
            <select
              id="explain-what"
              value={shell ? "shell" : "tool"}
              onChange={(e) => setShell(e.target.value === "shell")}
              className={inputClass}
            >
              <option value="shell">A shell command</option>
              <option value="tool">Another tool</option>
            </select>
          </div>
        </div>
        {shell ? (
          <div>
            <label htmlFor="explain-command" className={labelClass}>
              Command
            </label>
            <input
              id="explain-command"
              value={command}
              spellCheck={false}
              placeholder="git status && pip install requests"
              onChange={(e) => setCommand(e.target.value)}
              className={cn(inputClass, "font-mono")}
            />
          </div>
        ) : (
          <div className="grid gap-3 sm:grid-cols-[1fr_10rem]">
            <div>
              <label htmlFor="explain-tool" className={labelClass}>
                Tool name
              </label>
              <input
                id="explain-tool"
                value={tool}
                spellCheck={false}
                placeholder="mcp__tempa__company-docs__search, Edit, WebFetch"
                onChange={(e) => setTool(e.target.value)}
                className={cn(inputClass, "font-mono")}
              />
            </div>
            <div>
              <label htmlFor="explain-type" className={labelClass}>
                When
              </label>
              <select
                id="explain-type"
                value={type}
                onChange={(e) => setType(e.target.value as "tool.pre" | "tool.post")}
                className={inputClass}
              >
                <option value="tool.pre">before the call</option>
                <option value="tool.post">after the call</option>
              </select>
            </div>
            <div className="sm:col-span-2">
              <label htmlFor="explain-input" className={labelClass}>
                Input (JSON)
              </label>
              <textarea
                id="explain-input"
                value={input}
                spellCheck={false}
                onChange={(e) => setInput(e.target.value)}
                className="h-20 w-full rounded-md border border-line bg-bg-elev p-2 font-mono text-xs text-fg outline-none focus:border-accent"
              />
            </div>
          </div>
        )}
        {problem ? (
          <p role="alert" className="text-xs text-err">
            {problem}
          </p>
        ) : null}
        <div>
          <button type="submit" className={secondaryButtonClass} disabled={explain.isPending}>
            Explain
          </button>
        </div>
      </form>
      <FormAlert error={explain.error} />
      {one ? (
        <div className="flex flex-col gap-2">
          <p className="text-xs text-fg-muted">
            On <Mono>{one.node}</Mono>
            {one.changed ? " · the draft decides differently from live" : ""}
          </p>
          <div className="grid gap-4 md:grid-cols-2">
            <TraceView title="Draft" decision={one.draft} />
            <TraceView title={`Live${result?.live ? ` (${result.live.ref})` : ""}`} decision={one.live} />
          </div>
        </div>
      ) : null}
    </Card>
  );
}

function NameForm({
  label,
  action,
  hint,
  initial,
  busy,
  onCancel,
  onSubmit,
}: {
  label: string;
  action: string;
  hint: string;
  initial: string;
  busy: boolean;
  onCancel: () => void;
  onSubmit: (name: string) => void;
}) {
  const [name, setName] = useState(initial);
  const problem =
    name && !validBundleName(name)
      ? "Lowercase letters, digits and underscores, starting with a letter (it is the Rego package)."
      : null;
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit(name);
      }}
    >
      <div>
        <label htmlFor="bundle-name" className={labelClass}>
          {label}
        </label>
        <input
          id="bundle-name"
          value={name}
          spellCheck={false}
          maxLength={64}
          aria-invalid={problem ? true : undefined}
          aria-describedby={problem ? "bundle-name-problem" : undefined}
          onChange={(e) => setName(e.target.value.trim())}
          className={cn(inputClass, "font-mono")}
        />
        {problem ? (
          <p id="bundle-name-problem" className="mt-1 text-xs text-err">
            {problem}
          </p>
        ) : null}
      </div>
      <p className="text-xs text-fg-muted">{hint}</p>
      <div className="flex justify-end gap-2">
        <button type="button" className={secondaryButtonClass} onClick={onCancel}>
          Cancel
        </button>
        <button
          type="submit"
          className={buttonClass}
          disabled={busy || !validBundleName(name) || name === initial}
        >
          {action}
        </button>
      </div>
    </form>
  );
}

function DeleteBundleForm({
  bundle,
  busy,
  onCancel,
  onDelete,
}: {
  bundle: PolicyBundleSummary;
  busy: boolean;
  onCancel: () => void;
  onDelete: (force: boolean) => void;
}) {
  const [force, setForce] = useState(false);
  const used = bundleUsedBy(bundle.used_by);
  return (
    <div className="flex flex-col gap-3">
      <p>
        The folder <Mono>{bundle.folder}/</Mono> ({bundle.files.length} files) is removed from the draft (not
        from the live config until the draft is published).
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

function NewFileForm({
  bundle,
  busy,
  onCancel,
  onCreate,
}: {
  bundle: PolicyBundleSummary;
  busy: boolean;
  onCancel: () => void;
  onCreate: (file: string) => void;
}) {
  const taken = new Set(bundle.files.map((f) => f.file));
  const suggestions = [`${bundle.name}_test.rego`, "samples.yaml"].filter((f) => !taken.has(f));
  const [name, setName] = useState(suggestions[0] ?? "rules.rego");
  const problem = !validPolicyFile(name)
    ? "A .rego file (a unit test ends in _test.rego) or samples.yaml."
    : taken.has(name)
      ? `${name} exists already.`
      : null;
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (!problem) onCreate(name);
      }}
    >
      <div>
        <label htmlFor="policy-file-name" className={labelClass}>
          File name
        </label>
        <input
          id="policy-file-name"
          value={name}
          spellCheck={false}
          aria-invalid={problem ? true : undefined}
          onChange={(e) => setName(e.target.value.trim())}
          className={cn(inputClass, "font-mono")}
        />
        <p className="mt-1 text-xs text-fg-muted">
          {problem ?? `A ${FILE_KIND_LABEL[policyFileKind(name)]} file; it starts from an example.`}
        </p>
      </div>
      {suggestions.length ? (
        <div className="flex flex-wrap gap-2 text-xs">
          {suggestions.map((s) => (
            <button key={s} type="button" className="underline" onClick={() => setName(s)}>
              {s}
            </button>
          ))}
        </div>
      ) : null}
      <div className="flex justify-end gap-2">
        <button type="button" className={secondaryButtonClass} onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" className={buttonClass} disabled={busy || problem !== null}>
          Create
        </button>
      </div>
    </form>
  );
}

"use client";

import { useMutation } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { createApiClient } from "@/lib/api";
import type { TenantSettings, TenantSettingsPatch } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import {
  KIND_LABELS,
  MAX_APPROVALS,
  NODE_KINDS,
  approvalsEffect,
  approvalsForm,
  approvalsFromForm,
  canChange,
  mcpUrlRows,
  mcpUrlsEffect,
  mcpUrlsFromRows,
  pullRequestsEffect,
  pullRequestsForm,
  pullRequestsFromForm,
  sourceNote,
  type ApprovalsForm,
  type McpUrlRow,
  type PublishingKey,
  type PullRequestsForm,
} from "@/lib/publishing-settings";
import { Dialog } from "./dialog";
import { FormAlert } from "./form-alert";
import { approvalsText } from "./tenant-settings-table";
import { Mono, buttonClass, inputClass, labelClass, secondaryButtonClass } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });

interface Pending {
  title: string;
  effect: string;
  patch: TenantSettingsPatch;
}

function Problem({ text }: { text: string | null }) {
  return text ? <FormAlert error={new Error(text)} /> : null;
}

/** One setting: its value and where it comes from, Edit, and its form while editing. */
function Block({
  title,
  value,
  note,
  onEdit,
  children,
}: {
  title: string;
  value: ReactNode;
  note: string;
  /** Absent: read-only for this viewer, or its form is open. */
  onEdit?: () => void;
  children?: ReactNode;
}) {
  return (
    <section
      aria-label={title}
      className="flex flex-col gap-2 border-t border-line pt-4 first:border-t-0 first:pt-0"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-medium text-fg">{title}</h3>
        {onEdit ? (
          <button type="button" className={secondaryButtonClass} onClick={onEdit}>
            Edit
          </button>
        ) : null}
      </div>
      <div className="text-sm break-all">{value}</div>
      <p className="text-xs text-fg-muted">{note}</p>
      {children}
    </section>
  );
}

function FormButtons({ onCancel, label = "Save" }: { onCancel: () => void; label?: string }) {
  return (
    <div className="flex gap-2">
      <button type="submit" className={buttonClass}>
        {label}
      </button>
      <button type="button" className={secondaryButtonClass} onClick={onCancel}>
        Cancel
      </button>
    </div>
  );
}

/** The approvals form: on or off, approvals per draft, and per kind of node where it differs. */
export function ApprovalsFields({
  form,
  onChange,
}: {
  form: ApprovalsForm;
  onChange: (form: ApprovalsForm) => void;
}) {
  return (
    <div className="flex flex-col gap-3">
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={form.on}
          onChange={(e) => onChange({ ...form, on: e.target.checked })}
        />
        Drafts need approvals before they are published
      </label>
      {form.on ? (
        <>
          <div className="max-w-48">
            <label htmlFor="approvals-required" className={labelClass}>
              Approvals per draft (0 to {MAX_APPROVALS})
            </label>
            <input
              id="approvals-required"
              inputMode="numeric"
              className={inputClass}
              value={form.required}
              onChange={(e) => onChange({ ...form, required: e.target.value })}
            />
          </div>
          <fieldset className="grid gap-3 sm:grid-cols-2">
            <legend className={`${labelClass} mb-2`}>
              Where a draft&apos;s changes lie under (empty: approvals per draft)
            </legend>
            {NODE_KINDS.map((kind) => (
              <div key={kind}>
                <label htmlFor={`approvals-${kind}`} className={labelClass}>
                  {KIND_LABELS[kind]}
                </label>
                <input
                  id={`approvals-${kind}`}
                  inputMode="numeric"
                  className={inputClass}
                  value={form.byKind[kind]}
                  onChange={(e) => onChange({ ...form, byKind: { ...form.byKind, [kind]: e.target.value } })}
                />
              </div>
            ))}
          </fieldset>
        </>
      ) : null}
    </div>
  );
}

/** The pull request form: on or off, and the prefix of the branches Tempa pushes. */
export function PullRequestFields({
  form,
  onChange,
}: {
  form: PullRequestsForm;
  onChange: (form: PullRequestsForm) => void;
}) {
  return (
    <div className="flex flex-col gap-3">
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={form.enabled}
          onChange={(e) => onChange({ ...form, enabled: e.target.checked })}
        />
        Open a pull request on the config repository for each draft
      </label>
      <div className="max-w-64">
        <label htmlFor="pull-requests-prefix" className={labelClass}>
          Branch prefix (ends in a slash)
        </label>
        <input
          id="pull-requests-prefix"
          className={inputClass}
          value={form.prefix}
          spellCheck={false}
          onChange={(e) => onChange({ ...form, prefix: e.target.value })}
        />
      </div>
    </div>
  );
}

/** The MCP url overrides: an endpoint name from the config and the https url to use instead. */
export function McpUrlFields({
  rows,
  onChange,
}: {
  rows: McpUrlRow[];
  onChange: (rows: McpUrlRow[]) => void;
}) {
  const set = (i: number, row: McpUrlRow) => onChange(rows.map((r, j) => (j === i ? row : r)));
  return (
    <div className="flex flex-col gap-2">
      {rows.map((row, i) => (
        <div key={i} className="grid gap-2 sm:grid-cols-[12rem_1fr_auto] sm:items-end">
          <div>
            <label htmlFor={`mcp-name-${i}`} className={labelClass}>
              Endpoint
            </label>
            <input
              id={`mcp-name-${i}`}
              className={inputClass}
              value={row.name}
              spellCheck={false}
              placeholder="company-docs"
              onChange={(e) => set(i, { ...row, name: e.target.value })}
            />
          </div>
          <div>
            <label htmlFor={`mcp-url-${i}`} className={labelClass}>
              Url (https)
            </label>
            <input
              id={`mcp-url-${i}`}
              className={inputClass}
              value={row.url}
              spellCheck={false}
              placeholder="https://mcp.example.com/mcp"
              onChange={(e) => set(i, { ...row, url: e.target.value })}
            />
          </div>
          <button
            type="button"
            className={secondaryButtonClass}
            aria-label={`Remove ${row.name || "this endpoint"}`}
            onClick={() => onChange(rows.filter((_, j) => j !== i))}
          >
            Remove
          </button>
        </div>
      ))}
      <button
        type="button"
        className={`${secondaryButtonClass} self-start`}
        onClick={() => onChange([...rows, { name: "", url: "" }])}
      >
        Add an endpoint
      </button>
    </div>
  );
}

/**
 * The publishing settings (TEMPA-272) for platform owners of the whole tenant: publish approvals (TEMPA-088),
 * pull requests from Tempa (TEMPA-089) and MCP endpoint url overrides. Each shows where its value comes from;
 * Edit opens its form, Save asks for confirmation with what the change does, and the change is
 * `PATCH /v1/tenant/settings` (audited by tempa-api). A refusal shows the API's message. A key the API does
 * not list as editable stays read-only.
 */
export function PublishingSettings({ initial }: { initial: TenantSettings }) {
  const [settings, setSettings] = useState(initial);
  const [editing, setEditing] = useState<PublishingKey | null>(null);
  const [approvals, setApprovals] = useState(() => approvalsForm(initial.platform.publish_approvals));
  const [pulls, setPulls] = useState(() => pullRequestsForm(initial.platform.config_pull_requests));
  const [rows, setRows] = useState<McpUrlRow[]>([]);
  const [invalid, setInvalid] = useState<string | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const [status, setStatus] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: (patch: TenantSettingsPatch) => api.updateTenantSettings(patch),
    onSuccess: (result) => {
      setSettings(result);
      setStatus(`Saved: ${pending?.title.toLowerCase() ?? "the setting"}.`);
      setPending(null);
      setEditing(null);
    },
  });

  const p = settings.platform;
  const edit = (key: PublishingKey) => {
    setInvalid(null);
    setStatus(null);
    save.reset();
    if (key === "publish_approvals") setApprovals(approvalsForm(p.publish_approvals));
    if (key === "config_pull_requests") setPulls(pullRequestsForm(p.config_pull_requests));
    if (key === "mcp_urls") {
      const current = mcpUrlRows(p.mcp_urls);
      setRows(current.length ? current : [{ name: "", url: "" }]);
    }
    setEditing(key);
  };
  const editor = (key: PublishingKey) =>
    canChange(settings, key) && editing !== key ? () => edit(key) : undefined;
  const note = (key: PublishingKey) => sourceNote(settings.sources[key], canChange(settings, key));
  const cancel = () => {
    setInvalid(null);
    setEditing(null);
  };
  const ask = (next: Pending) => {
    setInvalid(null);
    save.reset();
    setPending(next);
  };

  const urls = Object.entries(p.mcp_urls);
  const pr = p.config_pull_requests;

  return (
    <div className="flex flex-col gap-4">
      {status ? (
        <p role="status" className="text-sm text-fg-muted">
          {status}
        </p>
      ) : null}

      <Block
        title="Publish approvals"
        value={
          p.publish_approvals ? (
            <Mono>{approvalsText(p.publish_approvals)}</Mono>
          ) : (
            "None: a person who may publish publishes alone."
          )
        }
        note={note("publish_approvals")}
        onEdit={editor("publish_approvals")}
      >
        {editing === "publish_approvals" ? (
          <form
            className="flex flex-col gap-3"
            noValidate
            onSubmit={(e) => {
              e.preventDefault();
              const parsed = approvalsFromForm(approvals);
              if ("error" in parsed) return setInvalid(parsed.error);
              ask({
                title: "Publish approvals",
                effect: approvalsEffect(parsed.value),
                patch: { publish_approvals: parsed.value },
              });
            }}
          >
            <Problem text={invalid} />
            <ApprovalsFields form={approvals} onChange={setApprovals} />
            <FormButtons onCancel={cancel} />
          </form>
        ) : null}
      </Block>

      {p.config_mode === "managed" ? null : (
        <Block
          title="Pull requests from Tempa"
          value={
            pr?.enabled ? (
              <Mono>{`On, branches ${pr.branch_prefix}draft-…`}</Mono>
            ) : (
              "Off: drafts are committed to the config repository by hand."
            )
          }
          note={note("config_pull_requests")}
          onEdit={editor("config_pull_requests")}
        >
          {editing === "config_pull_requests" ? (
            <form
              className="flex flex-col gap-3"
              noValidate
              onSubmit={(e) => {
                e.preventDefault();
                const parsed = pullRequestsFromForm(pulls);
                if ("error" in parsed) return setInvalid(parsed.error);
                ask({
                  title: "Pull requests from Tempa",
                  effect: pullRequestsEffect(parsed.value),
                  patch: { config_pull_requests: parsed.value },
                });
              }}
            >
              <Problem text={invalid} />
              <PullRequestFields form={pulls} onChange={setPulls} />
              <FormButtons onCancel={cancel} />
            </form>
          ) : null}
        </Block>
      )}

      <Block
        title="MCP endpoint urls"
        value={
          urls.length ? (
            <Mono>{urls.map(([name, url]) => `${name}: ${url}`).join(", ")}</Mono>
          ) : (
            "None: every endpoint uses the url the config gives it."
          )
        }
        note={note("mcp_urls")}
        onEdit={editor("mcp_urls")}
      >
        {editing === "mcp_urls" ? (
          <form
            className="flex flex-col gap-3"
            noValidate
            onSubmit={(e) => {
              e.preventDefault();
              const parsed = mcpUrlsFromRows(rows);
              if ("error" in parsed) return setInvalid(parsed.error);
              ask({
                title: "MCP endpoint urls",
                effect: mcpUrlsEffect(parsed.value),
                patch: { mcp_urls: parsed.value },
              });
            }}
          >
            <Problem text={invalid} />
            <McpUrlFields rows={rows} onChange={setRows} />
            <FormButtons onCancel={cancel} />
          </form>
        ) : null}
      </Block>

      <Dialog
        open={pending !== null}
        onClose={() => setPending(null)}
        title={pending ? `Change the ${pending.title.toLowerCase()}?` : ""}
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setPending(null)}>
              Cancel
            </button>
            <button
              type="button"
              className={buttonClass}
              disabled={save.isPending}
              onClick={() => pending && save.mutate(pending.patch)}
            >
              {save.isPending ? "Saving…" : "Save"}
            </button>
          </>
        }
      >
        <p>{pending?.effect}</p>
        <p className="mt-2 text-xs text-fg-muted">The change is recorded in the audit log.</p>
        <div className="mt-3">
          <FormAlert error={save.error} />
        </div>
      </Dialog>
    </div>
  );
}

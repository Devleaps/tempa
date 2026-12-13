"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import type {
  IncidentList,
  IncidentSeverity,
  IncidentStatus,
  NewIncident,
  NotificationDraft,
  OperatorIncident,
} from "@/lib/api-types";
import { formatDateTime } from "@/lib/format";
import {
  INCIDENT_STATUSES,
  INCIDENT_STATUS_LABELS,
  SEVERITIES,
  SEVERITY_LABELS,
  checkedComponents,
} from "@/lib/status";
import { Dialog } from "./dialog";
import { message, operatorApi } from "./operator-actions";
import { Badge, Card, EmptyState, buttonClass, inputClass, labelClass, secondaryButtonClass } from "./ui";

const KEY = ["operator-incidents"];

function ErrorLine({ error }: { error: unknown }) {
  return error ? (
    <p role="alert" className="mt-3 text-sm text-err">
      {message(error)}
    </p>
  ) : null;
}

/**
 * The operators' incidents (TEMPA-131): open one on the public status page, post updates (resolved closes
 * it), and draft the customer e-mail, which Tempa never sends. An incident or update goes public only after
 * its preview is confirmed (TEMPA-282); docs/operations/incidents.md is the process.
 */
export function IncidentConsole({ initial }: { initial: IncidentList }) {
  const queryClient = useQueryClient();
  const { data } = useQuery({
    queryKey: KEY,
    queryFn: () => operatorApi.operatorIncidents(),
    initialData: initial,
  });
  const [status, setStatus] = useState<string | null>(null);
  const [updating, setUpdating] = useState<OperatorIncident | null>(null);
  const [draft, setDraft] = useState<NotificationDraft | null>(null);
  const refresh = () => queryClient.invalidateQueries({ queryKey: KEY });

  const drafting = useMutation({
    mutationFn: (id: string) => operatorApi.draftIncidentNotification(id),
    onSuccess: setDraft,
  });

  return (
    <>
      <p role="status" aria-live="polite" className="mb-3 text-sm text-fg">
        {status}
      </p>
      <NewIncidentForm
        catalogue={data.components}
        onDone={(incident) => {
          setStatus(`"${incident.title}" is on the status page.`);
          void refresh();
        }}
      />
      <Card title="Incidents" className="mt-4">
        {data.incidents.length ? (
          <ul className="flex flex-col divide-y divide-line">
            {data.incidents.map((incident) => (
              <li key={incident.id} className="flex flex-wrap items-start justify-between gap-3 py-3">
                <div className="min-w-0">
                  <p className="font-medium text-fg">{incident.title}</p>
                  <p className="text-xs text-fg-muted">
                    {SEVERITY_LABELS[incident.severity]} · {incident.components.join(", ")} · started{" "}
                    {formatDateTime(incident.started_at)} by {incident.created_by}
                  </p>
                  <p className="mt-1 text-sm text-fg-muted">{incident.updates[0]?.message}</p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={incident.status === "resolved" ? "ok" : "warn"}>
                    {INCIDENT_STATUS_LABELS[incident.status]}
                  </Badge>
                  {incident.status !== "resolved" ? (
                    <button
                      type="button"
                      className={secondaryButtonClass}
                      onClick={() => setUpdating(incident)}
                    >
                      Post update
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className={secondaryButtonClass}
                    disabled={drafting.isPending}
                    onClick={() => drafting.mutate(incident.id)}
                  >
                    Draft customer e-mail
                  </button>
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState title="No incidents">Nothing has been posted on the status page yet.</EmptyState>
        )}
        <ErrorLine error={drafting.error} />
      </Card>
      <UpdateDialog
        incident={updating}
        onClose={() => setUpdating(null)}
        onDone={(incident) => {
          setUpdating(null);
          setStatus(`"${incident.title}" is ${INCIDENT_STATUS_LABELS[incident.status].toLowerCase()}.`);
          void refresh();
        }}
      />
      <Dialog
        open={draft !== null}
        onClose={() => setDraft(null)}
        title="Customer e-mail (draft)"
        description={draft?.note}
        wide
        actions={
          <button type="button" className={secondaryButtonClass} onClick={() => setDraft(null)}>
            Close
          </button>
        }
      >
        {draft ? (
          <div className="flex flex-col gap-3 text-sm">
            <p>
              <span className="text-fg-muted">To:</span> {draft.to.join(", ")}
            </p>
            <p className="break-all">
              <span className="text-fg-muted">BCC ({draft.bcc.length}):</span>{" "}
              {draft.bcc.join(", ") || "nobody"}
            </p>
            <p>
              <span className="text-fg-muted">Subject:</span> {draft.subject}
            </p>
            <label htmlFor="draft-body" className={labelClass}>
              Body
            </label>
            <textarea id="draft-body" readOnly rows={16} value={draft.body} className={inputClass} />
          </div>
        ) : null}
      </Dialog>
    </>
  );
}

/**
 * What customers will read on the public status page (TEMPA-282): shown before anything is posted, so an
 * operator checks the words first.
 */
export function IncidentPreview({
  title,
  severity,
  components,
  status,
  message,
}: {
  title: string;
  severity: IncidentSeverity;
  components: string[];
  status: IncidentStatus;
  message: string;
}) {
  return (
    <div className="flex flex-col gap-3 text-sm">
      <p className="text-fg-muted">
        Everyone can read this on the public status page as soon as you publish it. Check that it names no
        customer, tenant or person.
      </p>
      <div className="rounded-md border border-line bg-bg px-3 py-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="font-medium text-fg">{title}</p>
          <Badge tone={status === "resolved" ? "ok" : "warn"}>{INCIDENT_STATUS_LABELS[status]}</Badge>
        </div>
        <p className="text-xs text-fg-muted">
          {SEVERITY_LABELS[severity]} · {components.join(", ")}
        </p>
        <p className="mt-2 whitespace-pre-wrap text-fg">{message}</p>
      </div>
    </div>
  );
}

/** The confirmation of a new incident: a preview, and the one button that posts it. */
export function NewIncidentConfirm({
  incident,
  catalogue,
  pending,
  error,
  onEdit,
  onPublish,
}: {
  incident: NewIncident | null;
  catalogue: Record<string, string>;
  pending: boolean;
  error: unknown;
  onEdit: () => void;
  onPublish: (incident: NewIncident) => void;
}) {
  return (
    <Dialog
      open={incident !== null}
      onClose={onEdit}
      title="Publish this incident?"
      description="Preview of the status page entry"
      actions={
        <>
          <button type="button" className={secondaryButtonClass} onClick={onEdit}>
            Edit
          </button>
          <button
            type="button"
            className={buttonClass}
            disabled={pending}
            onClick={() => incident && onPublish(incident)}
          >
            Publish on the status page
          </button>
        </>
      }
    >
      {incident ? (
        <>
          <IncidentPreview
            title={incident.title}
            severity={incident.severity}
            components={incident.components.map((id) => catalogue[id] ?? id)}
            status="investigating"
            message={incident.message}
          />
          <ErrorLine error={error} />
        </>
      ) : null}
    </Dialog>
  );
}

export function NewIncidentForm({
  catalogue,
  onDone,
}: {
  catalogue: Record<string, string>;
  onDone: (incident: OperatorIncident) => void;
}) {
  const [title, setTitle] = useState("");
  const [severity, setSeverity] = useState<IncidentSeverity>("sev3");
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [preview, setPreview] = useState<NewIncident | null>(null);
  const create = useMutation({
    mutationFn: operatorApi.createIncident,
    onSuccess: (incident) => {
      setTitle("");
      setText("");
      setChecked({});
      setPreview(null);
      onDone(incident);
    },
  });

  // Submitting only builds the preview; the confirmation dialog posts it.
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const { components, problem } = checkedComponents(catalogue, checked);
    setProblem(problem);
    if (!problem) setPreview({ title, severity, components, message: text });
  };

  return (
    <Card
      title="Open an incident"
      description="Public on the status page once you confirm the preview. Write for customers: no names, no tenants."
    >
      <form onSubmit={submit} className="grid gap-3">
        <div className="grid gap-3 sm:grid-cols-[2fr_1fr]">
          <div>
            <label htmlFor="i-title" className={labelClass}>
              Title
            </label>
            <input
              id="i-title"
              required
              minLength={3}
              maxLength={200}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              className={inputClass}
            />
          </div>
          <div>
            <label htmlFor="i-severity" className={labelClass}>
              Severity
            </label>
            <select
              id="i-severity"
              value={severity}
              onChange={(e) => setSeverity(e.target.value as IncidentSeverity)}
              className={inputClass}
            >
              {SEVERITIES.map((s) => (
                <option key={s} value={s}>
                  {SEVERITY_LABELS[s]}
                </option>
              ))}
            </select>
          </div>
        </div>
        <fieldset>
          <legend className={labelClass}>Affected components</legend>
          <div className="flex flex-wrap gap-4">
            {Object.entries(catalogue).map(([id, name]) => (
              <label key={id} className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={checked[id] ?? false}
                  onChange={(e) => setChecked({ ...checked, [id]: e.target.checked })}
                />
                {name}
              </label>
            ))}
          </div>
        </fieldset>
        <div>
          <label htmlFor="i-message" className={labelClass}>
            First update
          </label>
          <textarea
            id="i-message"
            required
            maxLength={4000}
            rows={3}
            value={text}
            onChange={(e) => setText(e.target.value)}
            className={inputClass}
          />
        </div>
        <div>
          <button type="submit" className={buttonClass}>
            Preview
          </button>
        </div>
        {problem ? (
          <p role="alert" className="text-sm text-err">
            {problem}
          </p>
        ) : null}
      </form>
      <NewIncidentConfirm
        incident={preview}
        catalogue={catalogue}
        pending={create.isPending}
        error={create.error}
        onEdit={() => {
          create.reset();
          setPreview(null);
        }}
        onPublish={(incident) => create.mutate(incident)}
      />
    </Card>
  );
}

function UpdateDialog({
  incident,
  onClose,
  onDone,
}: {
  incident: OperatorIncident | null;
  onClose: () => void;
  onDone: (incident: OperatorIncident) => void;
}) {
  const [next, setNext] = useState<IncidentStatus>("identified");
  const [text, setText] = useState("");
  const [previewing, setPreviewing] = useState(false);
  const post = useMutation({
    mutationFn: (v: { id: string; status: IncidentStatus; message: string }) =>
      operatorApi.postIncidentUpdate(v.id, { status: v.status, message: v.message }),
    onSuccess: (updated) => {
      setText("");
      setPreviewing(false);
      onDone(updated);
    },
  });
  // Submitting the form only shows the preview; "Publish update" there posts it.
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setPreviewing(true);
  };

  return (
    <Dialog
      open={incident !== null}
      onClose={() => {
        post.reset();
        setPreviewing(false);
        onClose();
      }}
      title={incident ? `Update: ${incident.title}` : ""}
      description={
        previewing
          ? "Preview of the status page entry"
          : "Public on the status page once you confirm the preview. Resolved closes the incident."
      }
      actions={
        previewing ? (
          <UpdateConfirmActions
            pending={post.isPending}
            onEdit={() => {
              post.reset();
              setPreviewing(false);
            }}
            onPublish={() => incident && post.mutate({ id: incident.id, status: next, message: text })}
          />
        ) : (
          <button type="submit" form="incident-update" className={buttonClass}>
            Preview
          </button>
        )
      }
    >
      {previewing && incident ? (
        <>
          <IncidentPreview
            title={incident.title}
            severity={incident.severity}
            components={incident.components}
            status={next}
            message={text}
          />
          <ErrorLine error={post.error} />
        </>
      ) : (
        <UpdateForm next={next} onNext={setNext} text={text} onText={setText} onSubmit={submit} />
      )}
    </Dialog>
  );
}

/** The update's confirmation buttons: back to the form, or post it publicly. */
export function UpdateConfirmActions({
  pending,
  onEdit,
  onPublish,
}: {
  pending: boolean;
  onEdit: () => void;
  onPublish: () => void;
}) {
  return (
    <>
      <button type="button" className={secondaryButtonClass} onClick={onEdit}>
        Edit
      </button>
      <button type="button" className={buttonClass} disabled={pending} onClick={onPublish}>
        Publish update
      </button>
    </>
  );
}

function UpdateForm({
  next,
  onNext,
  text,
  onText,
  onSubmit,
}: {
  next: IncidentStatus;
  onNext: (status: IncidentStatus) => void;
  text: string;
  onText: (text: string) => void;
  onSubmit: (event: FormEvent) => void;
}) {
  return (
    <form id="incident-update" onSubmit={onSubmit} className="grid gap-3">
      <div>
        <label htmlFor="u-status" className={labelClass}>
          Status
        </label>
        <select
          id="u-status"
          value={next}
          onChange={(e) => onNext(e.target.value as IncidentStatus)}
          className={inputClass}
        >
          {INCIDENT_STATUSES.map((s) => (
            <option key={s} value={s}>
              {INCIDENT_STATUS_LABELS[s]}
            </option>
          ))}
        </select>
      </div>
      <div>
        <label htmlFor="u-message" className={labelClass}>
          Update
        </label>
        <textarea
          id="u-message"
          required
          maxLength={4000}
          rows={4}
          value={text}
          onChange={(e) => onText(e.target.value)}
          className={inputClass}
        />
      </div>
    </form>
  );
}

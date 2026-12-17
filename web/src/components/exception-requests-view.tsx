"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useId, useState } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { ExceptionRequest, ExceptionRequestInbox } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { MAX_COMMAND, STATUS_LABEL, STATUS_TONE, commandProblem } from "@/lib/exceptions";
import { formatDateTime } from "@/lib/format";
import { harnessLabel } from "@/lib/harness";
import type { PickerNode } from "@/lib/node-picker";
import { Dialog } from "./dialog";
import { NodePicker } from "./node-picker";
import {
  Badge,
  EmptyState,
  Mono,
  buttonClass,
  dangerButtonClass,
  inputClass,
  labelClass,
  secondaryButtonClass,
} from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });
const small = `${secondaryButtonClass} h-8 px-3 text-xs`;
const link = "text-fg underline underline-offset-2 hover:text-accent";

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

/**
 * The exception requests the viewer may decide (TEMPA-278): Make a draft (a config draft with a policy
 * exception on the requester's node, or another node in the viewer's scope, that then goes through the normal
 * approval and publish) or Decline with a reason the requester sees.
 */
export function ExceptionRequestsView({
  initial,
  nodes,
}: {
  initial: ExceptionRequestInbox;
  /** The nodes where the viewer may approve config: where a draft may go. */
  nodes: readonly PickerNode[];
}) {
  const queryClient = useQueryClient();
  const [all, setAll] = useState(false);
  const key = ["exception-requests", all ? "all" : "open"];
  const { data, error } = useQuery({
    queryKey: key,
    queryFn: () => api.exceptionRequests(all ? "all" : "open"),
    initialData: all ? undefined : initial,
  });
  const [drafting, setDrafting] = useState<ExceptionRequest | null>(null);
  const [declining, setDeclining] = useState<ExceptionRequest | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["exception-requests"] });

  return (
    <div className="flex flex-col gap-4">
      <p role="status" aria-live="polite" className="sr-only">
        {status}
      </p>
      {status ? (
        <p className="rounded-md border border-ok/40 px-3 py-2 text-sm text-fg" aria-hidden>
          {status}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {message(error)}
        </p>
      ) : null}
      <label className="flex items-center gap-2 text-sm text-fg-muted">
        <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
        Show decided requests too
      </label>

      {!data ? null : data.requests.length === 0 ? (
        <EmptyState title={all ? "No requests" : "Nothing waiting"}>
          When a developer on a node you approve asks for an exception, it shows here.
        </EmptyState>
      ) : (
        <ul className="flex flex-col gap-3">
          {data.requests.map((r) => (
            <RequestCard
              key={r.id}
              request={r}
              onDraft={() => {
                setStatus(null);
                setDrafting(r);
              }}
              onDecline={() => {
                setStatus(null);
                setDeclining(r);
              }}
            />
          ))}
        </ul>
      )}

      {drafting ? (
        <DraftDialog
          request={drafting}
          nodes={nodes}
          onClose={() => setDrafting(null)}
          onDone={(made) => {
            setDrafting(null);
            setStatus(
              `A draft is made: ${made.draft?.title ?? "see Config"}. It needs an approval before publish.`,
            );
            void refresh();
          }}
        />
      ) : null}
      {declining ? (
        <DeclineDialog
          request={declining}
          onClose={() => setDeclining(null)}
          onDone={() => {
            setDeclining(null);
            setStatus("The request is declined; the requester sees your reason.");
            void refresh();
          }}
        />
      ) : null}
    </div>
  );
}

function RequestCard({
  request: r,
  onDraft,
  onDecline,
}: {
  request: ExceptionRequest;
  onDraft: () => void;
  onDecline: () => void;
}) {
  return (
    <li className="rounded-lg border border-line bg-bg-elev p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="text-sm font-medium text-fg">
            {r.requester ?? "Someone"} on {r.decision.team ?? r.decision.node}
          </p>
          <p className="text-xs text-fg-muted">
            {r.decision.decision} of <Mono>{r.decision.tool}</Mono> by{" "}
            <Mono>{r.decision.policy_ids.join(", ")}</Mono>
            {r.decision.harness ? ` in ${harnessLabel(r.decision.harness)}` : ""},{" "}
            {formatDateTime(r.decision.at)}
          </p>
        </div>
        <Badge tone={STATUS_TONE[r.status]}>{STATUS_LABEL[r.status]}</Badge>
      </div>
      <p className="mt-3 whitespace-pre-wrap break-words text-sm text-fg">{r.reason}</p>
      {r.command ? (
        <p className="mt-2 text-xs text-fg-muted">
          Proposed command: <Mono>{r.command}</Mono>
        </p>
      ) : null}
      {r.decline_reason ? (
        <p className="mt-2 text-xs text-fg-muted">
          Declined by {r.decided_by}: {r.decline_reason}
        </p>
      ) : null}
      {r.draft ? (
        <p className="mt-2 text-xs text-fg-muted">
          Draft by {r.decided_by} on {r.draft.node}:{" "}
          <Link href={`/config/drafts/${encodeURIComponent(r.draft.id)}`} className={link}>
            {r.draft.title}
          </Link>{" "}
          ({r.draft.status})
        </p>
      ) : null}
      {r.status === "open" ? (
        <div className="mt-3 flex flex-wrap gap-2">
          <button type="button" className={`${buttonClass} h-8 px-3 text-xs`} onClick={onDraft}>
            Make a draft
          </button>
          <button type="button" className={small} onClick={onDecline}>
            Decline
          </button>
        </div>
      ) : null}
    </li>
  );
}

function DraftDialog({
  request,
  nodes,
  onClose,
  onDone,
}: {
  request: ExceptionRequest;
  nodes: readonly PickerNode[];
  onClose: () => void;
  onDone: (request: ExceptionRequest) => void;
}) {
  const id = useId();
  const [node, setNode] = useState(request.decision.node);
  const [command, setCommand] = useState(request.command ?? "");
  const [waives, setWaives] = useState(request.decision.policy_ids.join(", "));
  const problem = command.trim() ? commandProblem(command) : "Give the command the exception allows.";
  const waived = waives
    .split(",")
    .map((w) => w.trim())
    .filter(Boolean);
  const make = useMutation({
    mutationFn: () =>
      api.draftFromExceptionRequest(request.id, { node, command: command.trim(), waives: waived }),
    onSuccess: (body) => onDone(body.request),
  });
  return (
    <Dialog
      open
      onClose={onClose}
      title="Make a draft"
      description="A config draft with a policy exception. Someone else approves it, then it is published as usual."
      actions={
        <>
          <button type="button" className={secondaryButtonClass} onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className={buttonClass}
            disabled={problem !== null || !waived.length || make.isPending}
            onClick={() => make.mutate()}
          >
            Make the draft
          </button>
        </>
      }
    >
      <label htmlFor={`${id}-node`} className={labelClass}>
        Node
      </label>
      <NodePicker
        id={`${id}-node`}
        nodes={nodes}
        value={node}
        onChange={setNode}
        placeholder="Choose a node"
      />
      <p className="mt-1 text-xs text-fg-muted">
        The requester&apos;s node, or one above it you approve for.
      </p>
      <label htmlFor={`${id}-command`} className={`${labelClass} mt-3`}>
        Command it allows
      </label>
      <input
        id={`${id}-command`}
        className={`${inputClass} font-mono`}
        maxLength={MAX_COMMAND}
        placeholder="terraform plan:*"
        value={command}
        onChange={(e) => setCommand(e.target.value)}
      />
      <label htmlFor={`${id}-waives`} className={`${labelClass} mt-3`}>
        Policies it waives
      </label>
      <input
        id={`${id}-waives`}
        className={`${inputClass} font-mono`}
        value={waives}
        onChange={(e) => setWaives(e.target.value)}
      />
      <p className="mt-1 text-xs text-fg-muted">
        Only these. A call another policy denies stays denied, and a chain of commands is never covered.
      </p>
      {problem && command.trim() ? (
        <p role="alert" className="mt-2 text-sm text-err">
          {problem}
        </p>
      ) : null}
      {make.error ? (
        <p role="alert" className="mt-2 text-sm text-err">
          {message(make.error)}
        </p>
      ) : null}
    </Dialog>
  );
}

function DeclineDialog({
  request,
  onClose,
  onDone,
}: {
  request: ExceptionRequest;
  onClose: () => void;
  onDone: () => void;
}) {
  const id = useId();
  const [reason, setReason] = useState("");
  const decline = useMutation({
    mutationFn: () => api.declineExceptionRequest(request.id, reason.trim()),
    onSuccess: onDone,
  });
  return (
    <Dialog
      open
      onClose={onClose}
      title="Decline this request?"
      actions={
        <>
          <button type="button" className={secondaryButtonClass} onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className={dangerButtonClass}
            disabled={!reason.trim() || decline.isPending}
            onClick={() => decline.mutate()}
          >
            Decline
          </button>
        </>
      }
    >
      <label htmlFor={`${id}-reason`} className={labelClass}>
        Reason (the requester sees it)
      </label>
      <textarea
        id={`${id}-reason`}
        className={`${inputClass} h-24 py-2`}
        maxLength={1000}
        value={reason}
        onChange={(e) => setReason(e.target.value)}
      />
      {decline.error ? (
        <p role="alert" className="mt-2 text-sm text-err">
          {message(decline.error)}
        </p>
      ) : null}
    </Dialog>
  );
}

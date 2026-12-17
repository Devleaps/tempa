"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { ExceptionRequest, MyDecision, MyDecisionList } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { MAX_COMMAND, STATUS_LABEL, STATUS_TONE, commandProblem, draftLabel } from "@/lib/exceptions";
import { formatDateTime } from "@/lib/format";
import { harnessLabel } from "@/lib/harness";
import { ConfirmDialog, Dialog } from "./dialog";
import { DecisionReason } from "./my-profile";
import {
  Badge,
  Card,
  EmptyState,
  Mono,
  TableFrame,
  buttonClass,
  inputClass,
  labelClass,
  secondaryButtonClass,
  td,
  th,
} from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });
const DECISIONS = ["my-decisions"];
const REQUESTS = ["my-exception-requests"];
const small = `${secondaryButtonClass} h-8 px-3 text-xs`;

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

/**
 * My decisions (TEMPA-278, part of TEMPA-259): the viewer's own recent denies and asks, each with Ask for an
 * exception (a reason and, optionally, the command to allow), and the viewer's requests with their status,
 * an approver's reason and the draft made from them. Through TanStack Query and the BFF proxy.
 */
export function MyDecisionsView({
  initial,
  requests: initialRequests,
}: {
  initial: MyDecisionList;
  requests: ExceptionRequest[];
}) {
  const queryClient = useQueryClient();
  const decisions = useQuery({ queryKey: DECISIONS, queryFn: () => api.myDecisions(), initialData: initial });
  const requests = useQuery({
    queryKey: REQUESTS,
    queryFn: async () => (await api.myExceptionRequests()).requests,
    initialData: initialRequests,
  });
  const [asking, setAsking] = useState<MyDecision | null>(null);
  const [withdrawing, setWithdrawing] = useState<ExceptionRequest | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const refresh = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: DECISIONS }),
      queryClient.invalidateQueries({ queryKey: REQUESTS }),
    ]);

  const withdraw = useMutation({
    mutationFn: (request: ExceptionRequest) => api.withdrawExceptionRequest(request.id),
    onSuccess: () => {
      setWithdrawing(null);
      setStatus("Your request is withdrawn.");
    },
    onSettled: refresh,
  });

  return (
    <div className="flex flex-col gap-6">
      <p role="status" aria-live="polite" className="sr-only">
        {status}
      </p>
      {status ? (
        <p className="rounded-md border border-ok/40 px-3 py-2 text-sm text-fg" aria-hidden>
          {status}
        </p>
      ) : null}
      {decisions.error ? (
        <p role="alert" className="rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {message(decisions.error)}
        </p>
      ) : null}

      <Card
        title="Recent decisions"
        description="Calls Tempa denied or asked you to confirm, the last 30 days. The log keeps no command: to see the full trace, type the command again under Explain on My profile."
      >
        <DecisionsTable
          decisions={decisions.data.decisions}
          onAsk={(d) => {
            setStatus(null);
            setAsking(d);
          }}
        />
      </Card>

      <Card title="My exception requests">
        <RequestsTable requests={requests.data} onWithdraw={setWithdrawing} />
      </Card>

      {asking ? (
        <AskDialog
          decision={asking}
          onClose={() => setAsking(null)}
          onDone={(created) => {
            setAsking(null);
            setStatus(
              created
                ? "Your request is sent to the approvers of your team."
                : "You already asked for this one: your open request is unchanged.",
            );
            void refresh();
          }}
        />
      ) : null}

      <ConfirmDialog
        open={withdrawing !== null}
        title="Withdraw this request?"
        confirmLabel="Withdraw"
        busy={withdraw.isPending}
        onConfirm={() => withdrawing && withdraw.mutate(withdrawing)}
        onCancel={() => setWithdrawing(null)}
      >
        <p>The approvers no longer see it. You can ask again later.</p>
        {withdraw.error ? (
          <p role="alert" className="mt-3 text-sm text-err">
            {message(withdraw.error)}
          </p>
        ) : null}
      </ConfirmDialog>
    </div>
  );
}

/** The viewer's decisions, each with its rule and the reason the harness showed (TEMPA-259). */
export function DecisionsTable({
  decisions,
  onAsk,
}: {
  decisions: MyDecision[];
  onAsk: (d: MyDecision) => void;
}) {
  if (!decisions.length) {
    return (
      <EmptyState title="Nothing denied">Tempa did not deny or question any of your calls lately.</EmptyState>
    );
  }
  return (
    <TableFrame label="My recent decisions">
      <thead>
        <tr>
          <th className={th}>When</th>
          <th className={th}>Tool</th>
          <th className={th}>Decision</th>
          <th className={th}>Why</th>
          <th className={th}>Team</th>
          <th className={th}>
            <span className="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {decisions.map((d) => (
          <tr key={d.id}>
            <td className={`${td} whitespace-nowrap`}>{formatDateTime(d.at)}</td>
            <td className={td}>
              <Mono>{d.tool ?? "—"}</Mono>
              {d.harness ? <p className="text-xs text-fg-muted">{harnessLabel(d.harness)}</p> : null}
            </td>
            <td className={td}>
              <Badge tone={d.decision === "deny" ? "err" : "warn"}>{d.decision}</Badge>
            </td>
            <td className={td}>
              <DecisionReason decision={d} />
            </td>
            <td className={td}>{d.team ?? d.node ?? "—"}</td>
            <td className={`${td} text-right`}>
              {d.request ? (
                <Badge tone={STATUS_TONE[d.request.status]}>{STATUS_LABEL[d.request.status]}</Badge>
              ) : d.exception ? (
                <button type="button" className={small} onClick={() => onAsk(d)}>
                  Ask for an exception
                </button>
              ) : (
                <span className="text-xs text-fg-subtle" title="Tempa enforces this rule itself">
                  no exception possible
                </span>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

function RequestsTable({
  requests,
  onWithdraw,
}: {
  requests: ExceptionRequest[];
  onWithdraw: (r: ExceptionRequest) => void;
}) {
  if (!requests.length) {
    return <EmptyState title="No requests">When you ask for an exception, its status shows here.</EmptyState>;
  }
  return (
    <TableFrame label="My exception requests">
      <thead>
        <tr>
          <th className={th}>Asked</th>
          <th className={th}>Rule</th>
          <th className={th}>Status</th>
          <th className={th}>
            <span className="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {requests.map((r) => (
          <tr key={r.id}>
            <td className={`${td} whitespace-nowrap`}>{formatDateTime(r.created_at)}</td>
            <td className={`${td} break-all`}>
              <Mono>{r.decision.policy_ids.join(", ")}</Mono>
              {r.command ? <p className="text-xs text-fg-muted">for {r.command}</p> : null}
            </td>
            <td className={td}>
              <Badge tone={STATUS_TONE[r.status]}>{STATUS_LABEL[r.status]}</Badge>
              {r.decline_reason ? <p className="mt-1 text-xs text-fg">{r.decline_reason}</p> : null}
              {r.draft ? (
                <p className="mt-1 text-xs text-fg-muted">The change is {draftLabel(r.draft.status)}.</p>
              ) : null}
            </td>
            <td className={`${td} text-right`}>
              {r.status === "open" ? (
                <button type="button" className={small} onClick={() => onWithdraw(r)}>
                  Withdraw
                </button>
              ) : null}
            </td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

function AskDialog({
  decision,
  onClose,
  onDone,
}: {
  decision: MyDecision;
  onClose: () => void;
  onDone: (created: boolean) => void;
}) {
  const id = useId();
  const [reason, setReason] = useState("");
  const [command, setCommand] = useState("");
  const problem = commandProblem(command);
  const ask = useMutation({
    mutationFn: () =>
      api.requestException({
        decision: decision.id,
        at: decision.at,
        reason: reason.trim(),
        command: command.trim() || null,
      }),
    onSuccess: (body) => onDone(body.created),
  });
  return (
    <Dialog
      open
      onClose={onClose}
      title="Ask for an exception"
      description={`${decision.tool ?? "A call"} on ${formatDateTime(decision.at)}, by ${decision.policy_ids.join(", ")}`}
      actions={
        <>
          <button type="button" className={secondaryButtonClass} onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className={buttonClass}
            disabled={!reason.trim() || problem !== null || ask.isPending}
            onClick={() => ask.mutate()}
          >
            Send request
          </button>
        </>
      }
    >
      <p className="mb-3 text-fg-muted">
        The people who approve config for your team see your request. If they agree, the change goes through
        the normal review before it applies.
      </p>
      <label htmlFor={`${id}-reason`} className={labelClass}>
        Why is this call legitimate?
      </label>
      <textarea
        id={`${id}-reason`}
        className={`${inputClass} h-24 py-2`}
        maxLength={1000}
        value={reason}
        onChange={(e) => setReason(e.target.value)}
      />
      <label htmlFor={`${id}-command`} className={`${labelClass} mt-3`}>
        Command to allow (optional)
      </label>
      <input
        id={`${id}-command`}
        className={`${inputClass} font-mono`}
        maxLength={MAX_COMMAND}
        placeholder="terraform plan:*"
        value={command}
        onChange={(e) => setCommand(e.target.value)}
        aria-describedby={`${id}-command-help`}
      />
      <p id={`${id}-command-help`} className="mt-1 text-xs text-fg-muted">
        One plain command, exact or ending in :* for any arguments. Never include a secret, token or password
        here or in the reason: approvers read both, and they are kept with the request.
      </p>
      {problem ? (
        <p role="alert" className="mt-2 text-sm text-err">
          {problem}
        </p>
      ) : null}
      {ask.error ? (
        <p role="alert" className="mt-2 text-sm text-err">
          {message(ask.error)}
        </p>
      ) : null}
    </Dialog>
  );
}

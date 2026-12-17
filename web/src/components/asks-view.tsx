"use client";

/**
 * The asks report (#679): the tool calls Tempa asked developers about, the most first, with how they answered, the
 * suggestions and, for config editors, Draft this change: a tested draft that goes through the normal approval and
 * publish. The rows come from the server page; drafting goes through the BFF proxy.
 */
import { useMutation } from "@tanstack/react-query";
import { Download } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import {
  SUGGESTION_LABELS,
  asksCsv,
  changeText,
  draftKind,
  draftRequest,
  percent,
  shapeText,
  trendText,
  type AskDraftResult,
  type AskRow,
  type AskSuggestion,
  type AsksReport,
} from "@/lib/asks";
import { BFF_PREFIX } from "@/lib/bff";
import { formatNumber } from "@/lib/format";
import { EXCEPTIONS_HREF } from "@/lib/nav";
import {
  Badge,
  Card,
  EmptyState,
  Mono,
  TableFrame,
  buttonClass,
  inputClass,
  secondaryButtonClass,
  td,
  th,
} from "./ui";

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

function download(rows: AskRow[], node: string) {
  const blob = new Blob([asksCsv(rows)], { type: "text/csv" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `asks-${node}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

function Drafted({ result }: { result: AskDraftResult }) {
  const [sample] = result.tests.samples;
  const decided = (d: { decision?: string; error?: string } | null | undefined) =>
    d ? (d.error ? `error: ${d.error}` : (d.decision ?? "—")) : "—";
  return (
    <p className="mt-2 rounded-md border border-ok/40 px-3 py-2 text-xs" role="status">
      Draft{" "}
      <Link href={`/config/drafts/${encodeURIComponent(result.draft.id)}`} className={link}>
        {result.draft.title}
      </Link>{" "}
      adds {changeText(result.change)}. Not published: it goes through the normal approval.
      {sample ? (
        <>
          {" "}
          Tested on <Mono>{sample.label}</Mono>: live {decided(sample.live)}, draft {decided(sample.draft)}.
        </>
      ) : null}
    </p>
  );
}

function SuggestionItem({
  row,
  suggestion,
  node,
  canDraft,
  canSeeRequests,
}: {
  row: AskRow;
  suggestion: AskSuggestion;
  node: string;
  canDraft: boolean;
  canSeeRequests: boolean;
}) {
  const [command, setCommand] = useState("");
  const draft = useMutation({
    mutationFn: () => {
      const body = draftRequest(row, suggestion, node, command);
      if (!body) throw new Error("nothing to draft");
      return api.draftFromAsk(body);
    },
  });
  const kind = draftKind(suggestion.kind);
  return (
    <li className="border-b border-line py-3 last:border-0">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={suggestion.kind === "deny" ? "err" : suggestion.kind === "review" ? "warn" : "ok"}>
          {SUGGESTION_LABELS[suggestion.kind]}
        </Badge>
        <Mono>{shapeText(row.command_shape)}</Mono>
        <span className="text-xs text-fg-muted">({row.rule})</span>
      </div>
      <p className="mt-1 text-sm">{suggestion.reason}.</p>
      {suggestion.guidance ? <p className="mt-1 text-xs text-fg-muted">{suggestion.guidance}</p> : null}
      {suggestion.kind === "review" && canSeeRequests ? (
        <p className="mt-1 text-xs">
          <Link href={EXCEPTIONS_HREF} className={link}>
            The open exception requests
          </Link>
        </p>
      ) : null}
      {kind && suggestion.change ? (
        <p className="mt-1 text-xs text-fg-muted">Would add {changeText(suggestion.change)}.</p>
      ) : kind ? (
        <p className="mt-1 text-xs text-fg-muted">
          No config setting can express this: change the policy bundle in a draft.
        </p>
      ) : null}
      {kind && suggestion.change && canDraft ? (
        <div className="mt-2 flex flex-wrap items-end gap-2">
          {kind === "allow" ? (
            <label className="text-xs text-fg-muted">
              Narrower command (optional)
              <input
                className={`${inputClass} mt-1 h-8 w-64`}
                value={command}
                placeholder={suggestion.change.command ?? ""}
                onChange={(e) => setCommand(e.target.value)}
              />
            </label>
          ) : null}
          <button
            type="button"
            className={buttonClass}
            disabled={draft.isPending || draft.isSuccess}
            onClick={() => draft.mutate()}
          >
            {draft.isPending ? "Drafting…" : "Draft this change"}
          </button>
        </div>
      ) : null}
      {draft.error ? (
        <p role="alert" className="mt-2 text-xs text-err">
          {message(draft.error)}
        </p>
      ) : null}
      {draft.data ? <Drafted result={draft.data} /> : null}
    </li>
  );
}

export function AsksView({
  report,
  canDraft,
  canSeeRequests,
}: {
  report: AsksReport;
  /** `config.edit` on the tenant node, as tempa-api asks for a draft. */
  canDraft: boolean;
  /** The exception requests page: `config.approve`. */
  canSeeRequests: boolean;
}) {
  const rows = report.rows;
  const suggested = rows.flatMap((row) => row.suggestions.map((suggestion) => ({ row, suggestion })));
  const t = report.thresholds;
  if (!rows.length)
    return (
      <EmptyState title="No asks in this period">
        Tempa asked nobody to confirm a tool call here, or the developers' CLIs do not report asks yet (the
        asks report needs a tempa CLI that adds the command shape).
      </EmptyState>
    );
  return (
    <div className="flex flex-col gap-4">
      <Card
        id="suggestions"
        title="Suggestions"
        description={`Allow: approved at least ${percent(t.allow_rate)} of the time by at least ${t.min_developers} developers over ${t.min_asks} asks or more. Deny: rejected or abandoned at least ${percent(t.deny_rate)} of the time. Worth a look: ${t.min_exception_requests} or more open exception requests for the rule. A draft is never published by itself.`}
      >
        {suggested.length ? (
          <ul>
            {suggested.map(({ row, suggestion }) => (
              <SuggestionItem
                key={`${row.rule}|${row.command_shape}|${suggestion.kind}`}
                row={row}
                suggestion={suggestion}
                node={report.node}
                canDraft={canDraft}
                canSeeRequests={canSeeRequests}
              />
            ))}
          </ul>
        ) : (
          <p className="text-sm text-fg-muted">No ask meets a threshold in this period.</p>
        )}
      </Card>
      <Card
        id="asks"
        title="Asks per rule and command shape"
        description={`The command shape names the program and subcommand, the MCP tool or the tool and the kind of path, never the arguments. An answer counts when the harness logs it within ${report.answer_window_minutes} minutes; abandoned means Esc or no answer.`}
        actions={
          <button type="button" className={small} onClick={() => download(rows, report.node)}>
            <Download className="size-3.5" aria-hidden /> CSV
          </button>
        }
      >
        <TableFrame label="Asks per rule and command shape">
          <thead>
            <tr>
              {[
                "Command shape",
                "Rule",
                "Asks",
                "Trend",
                "Approved",
                "Rejected",
                "Abandoned",
                "Approval",
                "Developers",
                "Teams",
                "Exception requests",
              ].map((label) => (
                <th key={label} className={th} scope="col">
                  {label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={`${r.rule}|${r.command_shape}`}>
                <td className={td}>
                  <Mono>{shapeText(r.command_shape)}</Mono>
                </td>
                <td className={td}>
                  <Mono>{r.rule}</Mono>
                </td>
                <td className={`${td} text-right`}>{formatNumber(r.asks)}</td>
                <td className={`${td} text-right`} title={`${r.previous_asks} in the period before`}>
                  {trendText(r)}
                </td>
                <td className={`${td} text-right`}>{formatNumber(r.approved)}</td>
                <td className={`${td} text-right`}>{formatNumber(r.rejected)}</td>
                <td className={`${td} text-right`}>{formatNumber(r.abandoned)}</td>
                <td className={`${td} text-right`}>{percent(r.approval_rate)}</td>
                <td className={`${td} text-right`}>{formatNumber(r.developers)}</td>
                <td className={`${td} text-right`}>{formatNumber(r.teams)}</td>
                <td className={`${td} text-right`}>
                  {r.exception_requests.open && canSeeRequests ? (
                    <Link href={EXCEPTIONS_HREF} className={link}>
                      {r.exception_requests.open} open
                    </Link>
                  ) : (
                    r.exception_requests.open || "—"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </TableFrame>
      </Card>
    </div>
  );
}

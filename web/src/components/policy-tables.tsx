"use client";

import { FileCode, FlaskConical, ListChecks, Shield } from "lucide-react";
import { useRef } from "react";
import type {
  DecisionTrace,
  PolicyBundleSummary,
  PolicyFileKind,
  SampleDecision,
  SampleResult,
  UnitTestRun,
} from "@/lib/api-types";
import {
  DECISION_TONE,
  STATUS_TONE,
  bundleUsedBy,
  decisionText,
  lineCount,
  type LineMarker,
} from "@/lib/policies";
import { Badge, Mono, TableFrame, cn, td, th } from "./ui";

const FILE_ICONS: Record<PolicyFileKind, typeof FileCode> = {
  rule: Shield,
  test: FlaskConical,
  samples: ListChecks,
  other: FileCode,
};

export function PolicyFileIcon({ kind }: { kind: PolicyFileKind }) {
  const Icon = FILE_ICONS[kind] ?? FileCode;
  return <Icon className="size-3.5 shrink-0 text-fg-muted" aria-hidden strokeWidth={1.75} />;
}

/**
 * The draft's policy bundles: name, how many rule files, tests and samples, who uses it, the library pack it
 * comes from and its issues; the row's button opens the bundle.
 */
export function BundleList({
  bundles,
  selected,
  onOpen,
  onCreate,
}: {
  bundles: PolicyBundleSummary[];
  selected: string | null;
  onOpen: (bundle: PolicyBundleSummary) => void;
  onCreate?: () => void;
}) {
  return (
    <section aria-labelledby="policy-bundles">
      <div className="mb-1 flex items-center gap-2">
        <Shield className="size-4 shrink-0 text-fg-muted" aria-hidden strokeWidth={1.75} />
        <h3 id="policy-bundles" className="text-sm font-semibold">
          Policy bundles
        </h3>
        <span className="text-xs text-fg-subtle">
          <Mono>policies/&lt;bundle&gt;/</Mono>
        </span>
        {onCreate ? (
          <button
            type="button"
            className="ml-auto text-xs underline"
            onClick={onCreate}
            aria-label="New bundle"
          >
            New
          </button>
        ) : null}
      </div>
      {bundles.length ? (
        <ul className="flex flex-col">
          {bundles.map((bundle) => {
            const key = `${bundle.name}/${bundle.pack ?? ""}`;
            const errors = bundle.issues.filter((i) => i.level !== "warning").length;
            const warnings = bundle.issues.length - errors;
            const used = bundleUsedBy(bundle.used_by);
            return (
              <li key={key}>
                <button
                  type="button"
                  onClick={() => onOpen(bundle)}
                  aria-current={selected === key ? "true" : undefined}
                  aria-label={`Open bundle ${bundle.name}`}
                  className={cn(
                    "flex w-full min-w-0 flex-col rounded px-1 py-1 text-left hover:bg-bg-inset",
                    selected === key && "bg-bg-inset",
                  )}
                >
                  <span className="flex flex-wrap items-center gap-1.5">
                    <Mono className="text-xs font-medium">{bundle.name}</Mono>
                    {bundle.pack ? <Badge tone="neutral">pack {bundle.pack}</Badge> : null}
                    {errors ? <Badge tone="err">{errors} errors</Badge> : null}
                    {warnings ? <Badge tone="warn">{warnings} warnings</Badge> : null}
                  </span>
                  <span className="text-xs text-fg-subtle">
                    {bundle.rules} rule {bundle.rules === 1 ? "file" : "files"} · {bundle.tests}{" "}
                    {bundle.tests === 1 ? "test file" : "test files"}
                    {bundle.samples !== null ? ` · ${bundle.samples} samples` : ""}
                  </span>
                  <span className="text-xs text-fg-subtle">{used ?? "not used by any node"}</span>
                </button>
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="text-xs text-fg-muted">No policy bundles in this draft.</p>
      )}
    </section>
  );
}

/**
 * A monospace text editor with line numbers; a line with an issue is marked in the gutter (red for an
 * error, amber for a warning) with the messages as its title. The gutter scrolls with the text.
 */
export function CodeEditor({
  id,
  label,
  value,
  onChange,
  readOnly,
  markers,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  readOnly: boolean;
  markers: Map<number, LineMarker>;
}) {
  const gutter = useRef<HTMLDivElement>(null);
  const lines = lineCount(value);
  return (
    <div className="flex h-[26rem] overflow-hidden rounded-md border border-line bg-bg-inset focus-within:border-accent">
      <div
        ref={gutter}
        aria-hidden
        className="select-none overflow-hidden border-r border-line py-2 text-right font-mono text-xs leading-5 text-fg-subtle"
      >
        {Array.from({ length: lines }, (_, i) => {
          const marker = markers.get(i + 1);
          return (
            <div
              key={i}
              title={marker?.messages.join("\n")}
              data-marker={marker?.level}
              className={cn(
                "px-2",
                marker?.level === "error" && "bg-err/10 font-semibold text-err",
                marker?.level === "warning" && "font-semibold text-warn",
              )}
            >
              {marker ? "● " : ""}
              {i + 1}
            </div>
          );
        })}
      </div>
      <label htmlFor={id} className="sr-only">
        {label}
      </label>
      <textarea
        id={id}
        value={value}
        readOnly={readOnly}
        spellCheck={false}
        wrap="off"
        onChange={(e) => onChange(e.target.value)}
        onScroll={(e) => {
          if (gutter.current) gutter.current.scrollTop = e.currentTarget.scrollTop;
        }}
        className="h-full min-w-0 flex-1 resize-none bg-transparent p-2 font-mono text-xs leading-5 text-fg outline-none"
      />
    </div>
  );
}

const OUTCOME_TONE = { passed: "ok", failed: "err", error: "err", skipped: "neutral" } as const;

/** The Rego unit tests' results: one row per test rule, or why there are none. */
export function UnitTestTable({ run }: { run: UnitTestRun }) {
  if (run.status === "none")
    return (
      <p className="text-sm text-fg-muted">
        No unit tests: add a <Mono>*_test.rego</Mono> file.
      </p>
    );
  if (run.status === "skipped")
    return <p className="text-sm text-fg-muted">Unit tests were not run: {run.reason}</p>;
  return (
    <div className="flex flex-col gap-2">
      <p className="text-sm">
        <Badge tone={run.status === "passed" ? "ok" : "err"}>{run.status}</Badge> {run.passed} passed,{" "}
        {run.failed} failed{run.opa ? ` · opa ${run.opa}` : ""}
      </p>
      {run.issues.length ? (
        <ul className="flex flex-col gap-1" aria-label="Why the tests did not run">
          {run.issues.map((issue, i) => (
            <li key={i} className="font-mono text-xs text-err">
              {issue.file}
              {issue.line ? `:${issue.line}` : ""}: {issue.message}
            </li>
          ))}
        </ul>
      ) : null}
      {run.results.length ? (
        <TableFrame label="Unit test results">
          <thead>
            <tr>
              <th className={th}>Test</th>
              <th className={th}>Where</th>
              <th className={th}>Outcome</th>
            </tr>
          </thead>
          <tbody>
            {run.results.map((r) => (
              <tr key={`${r.file}:${r.name}`}>
                <td className={td}>
                  <Mono>{r.name}</Mono>
                  {r.message ? <p className="text-xs text-err">{r.message}</p> : null}
                </td>
                <td className={td}>
                  <Mono className="text-xs text-fg-muted">
                    {r.file}
                    {r.line ? `:${r.line}` : ""}
                  </Mono>
                </td>
                <td className={td}>
                  <Badge tone={OUTCOME_TONE[r.outcome]}>{r.outcome}</Badge>
                </td>
              </tr>
            ))}
          </tbody>
        </TableFrame>
      ) : null}
    </div>
  );
}

function DecisionCell({ decision }: { decision: SampleDecision | null }) {
  if (!decision) return <span className="text-xs text-fg-subtle">not live</span>;
  if ("error" in decision && decision.error)
    return <span className="text-xs text-warn">{decision.error}</span>;
  const d = decision as Extract<SampleDecision, { decision: string }>;
  return (
    <span className="flex flex-col gap-0.5">
      <span>
        <Badge tone={DECISION_TONE[d.decision] ?? "neutral"}>{d.decision}</Badge>
        {d.added ? <span className="ml-1 text-xs text-fg-subtle">(+{d.added} for this run)</span> : null}
      </span>
      {d.reason ? <span className="text-xs text-fg-muted">{d.reason}</span> : null}
      {d.guidance ? <span className="text-xs text-fg-muted">guidance: {d.guidance}</span> : null}
      {d.policy_ids.length ? <Mono className="text-xs text-fg-subtle">{d.policy_ids.join(", ")}</Mono> : null}
    </span>
  );
}

/**
 * Sample events with what they should get and what they get on the draft and on live. A sample tried from
 * the panel (not yet in samples.yaml) can be kept with `onKeep`.
 */
export function SampleTable({
  results,
  onKeep,
}: {
  results: SampleResult[];
  onKeep?: (result: SampleResult) => void;
}) {
  if (!results.length)
    return (
      <p className="text-sm text-fg-muted">
        No sample events: try a command below, or add <Mono>samples.yaml</Mono> to the bundle.
      </p>
    );
  return (
    <TableFrame label="Sample events, draft and live">
      <thead>
        <tr>
          <th className={th}>Sample</th>
          <th className={th}>Expected</th>
          <th className={th}>Draft</th>
          <th className={th}>Live</th>
          <th className={th}>Result</th>
        </tr>
      </thead>
      <tbody>
        {results.map((r, i) => (
          <tr key={`${r.source}:${r.name}:${i}`}>
            <td className={td}>
              <span className="font-medium">{r.name}</span>
              <Mono className="block text-xs text-fg-muted">{r.label}</Mono>
              <span className="text-xs text-fg-subtle">
                on {r.node}
                {r.source === "request" ? " · tried here" : ` · ${r.source}${r.line ? `:${r.line}` : ""}`}
              </span>
            </td>
            <td className={td}>
              {r.sample.expect ? (
                <Badge tone={DECISION_TONE[r.sample.expect] ?? "neutral"}>{r.sample.expect}</Badge>
              ) : (
                <span className="text-xs text-fg-subtle">nothing</span>
              )}
            </td>
            <td className={td}>
              <DecisionCell decision={r.draft} />
            </td>
            <td className={td}>
              <DecisionCell decision={r.live} />
            </td>
            <td className={td}>
              <span className="flex flex-col items-start gap-1">
                <Badge tone={STATUS_TONE[r.status]}>{r.status}</Badge>
                {r.changed ? <Badge tone="warn">differs from live</Badge> : null}
                {r.failures.map((f) => (
                  <span key={f} className="text-xs text-err">
                    {f}
                  </span>
                ))}
                {onKeep && r.source === "request" ? (
                  <button
                    type="button"
                    className="text-xs underline"
                    onClick={() => onKeep(r)}
                    aria-label={`Keep ${r.name} in samples.yaml`}
                  >
                    Keep in samples.yaml
                  </button>
                ) : null}
              </span>
            </td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

const PATH_TEXT: Record<string, string> = {
  shell_rules: "the Rego bundles on each command of the line",
  mcp_allowlist: "the MCP allowlist (the profile's endpoints and tools)",
  read_only: "reads and searches are always allowed",
  fetch_allowlist: "the documentation-domain allowlist",
  file_edit_guidance: "file-edit guidance (Rego and the Python checks)",
  none: "nothing: the harness's own permissions decide",
};

/** How one decision came about: which part of the engine ran, each bundle on its own, each command. */
export function TraceView({ title, decision }: { title: string; decision: SampleDecision | null }) {
  const trace: DecisionTrace | undefined =
    decision && !("error" in decision && decision.error)
      ? (decision as { trace?: DecisionTrace }).trace
      : undefined;
  return (
    <section className="flex min-w-0 flex-col gap-2" aria-label={`${title} decision trace`}>
      <h4 className="text-sm font-semibold">{title}</h4>
      <p className="text-sm">{decisionText(decision)}</p>
      {trace ? (
        <>
          <p className="text-xs text-fg-muted">
            Tool kind <Mono>{trace.kind ?? "none"}</Mono>, decided by {PATH_TEXT[trace.path] ?? trace.path}
            {trace.path === "shell_rules" && trace.default_decision
              ? `; a command no rule covers gets ${trace.default_decision}`
              : ""}
            .
          </p>
          {trace.bundles.length ? (
            <ul className="flex flex-col gap-1 text-xs" aria-label="Each bundle on its own">
              {trace.bundles.map((b) => (
                <li key={b.name}>
                  <Mono>{b.name}</Mono>:{" "}
                  {b.decisions.length || b.guidances.length
                    ? [
                        ...b.decisions.map((d) => `${d.action}${d.reason ? ` (${d.reason})` : ""}`),
                        ...b.guidances.map((g) => `guidance (${g})`),
                      ].join("; ")
                    : "no opinion"}
                </li>
              ))}
            </ul>
          ) : null}
          {trace.segments ? (
            <ol
              className="flex list-decimal flex-col gap-1 pl-5 text-xs"
              aria-label="Each command of the line"
            >
              {trace.segments.map((s, i) => (
                <li key={i}>
                  <Mono>{s.command}</Mono>:{" "}
                  {s.decisions.length
                    ? s.decisions.map((d) => `${d.bundle} ${d.action}`).join(", ")
                    : "no rule covers it"}
                </li>
              ))}
            </ol>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

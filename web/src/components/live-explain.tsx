"use client";

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { createApiClient } from "@/lib/api";
import type { LiveExplain, LiveExplainRequest, ViewAsPerson } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import {
  asSampleDecision,
  explainRequest,
  groupPeople,
  notDefaultTeamNote,
  type ExplainForm,
} from "@/lib/explain";
import { shortSha } from "@/lib/why";
import { FormAlert } from "./form-alert";
import { TraceView } from "./policy-tables";
import { Card, cn, inputClass, labelClass, secondaryButtonClass } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });

/**
 * A choice of the people whose view of the node the viewer may open (GET …/view-as), grouped by where their
 * role is. The first option is the node itself.
 */
export function PersonSelect({
  id,
  name,
  people,
  path,
  value,
  defaultValue,
  onChange,
  none = "The node itself",
}: {
  id: string;
  name?: string;
  people: readonly ViewAsPerson[];
  /** Node ids from the tenant down to the node. */
  path: readonly string[];
  value?: string;
  defaultValue?: string;
  onChange?: (email: string) => void;
  none?: string;
}) {
  return (
    <select
      id={id}
      name={name}
      value={value}
      defaultValue={defaultValue}
      onChange={onChange ? (e) => onChange(e.target.value) : undefined}
      className={inputClass}
    >
      <option value="">{none}</option>
      {groupPeople(people, path).map((g) => (
        <optgroup key={g.label} label={g.label}>
          {g.people.map((p) => (
            <option key={p.user_id} value={p.email}>
              {p.name ? `${p.name} (${p.email})` : p.email}
            </option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}

const EMPTY: ExplainForm = { shell: true, command: "", tool: "", type: "tool.pre", input: "{}", user: "" };

/**
 * One event against the node's live profile: the decision tempa-api's `decide` makes for it, with how it comes
 * about (the same trace as a draft's Explain), optionally as one of the node's people.
 */
export function LiveExplainPanel({
  node,
  path,
  people,
  user = "",
  mine,
  description = "What Tempa decides for a command or a tool call here, on the live config, and how it comes about",
}: {
  node: string;
  path: readonly string[];
  people: readonly ViewAsPerson[];
  /** The person the page is viewed as, preselected. */
  user?: string;
  /** My profile (TEMPA-258): explain against the viewer's own profile for this repo, not the node's. */
  mine?: { repo: string | null };
  description?: string;
}) {
  const [form, setForm] = useState<ExplainForm>({ ...EMPTY, user });
  const [problem, setProblem] = useState<string | null>(null);
  const explain = useMutation({
    mutationFn: ({ user: viewAs, ...event }: LiveExplainRequest) =>
      mine
        ? api.explainMine({ ...event, repo: mine.repo })
        : api.explainNode(node, { ...event, user: viewAs }),
  });
  const set = (patch: Partial<ExplainForm>) => setForm((f) => ({ ...f, ...patch }));
  const submit = () => {
    const request = explainRequest(form);
    if ("problem" in request) {
      setProblem(request.problem);
      return;
    }
    setProblem(null);
    explain.mutate(request.body);
  };
  const result: LiveExplain | undefined = explain.data;
  const note = notDefaultTeamNote(
    people.find((p) => p.email === form.user),
    node,
  );
  return (
    <Card title="Explain" description={description}>
      <form
        className="mb-3 flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <div className="grid gap-3 sm:grid-cols-[12rem_1fr]">
          <div>
            <label htmlFor="live-explain-what" className={labelClass}>
              Event
            </label>
            <select
              id="live-explain-what"
              value={form.shell ? "shell" : "tool"}
              onChange={(e) => set({ shell: e.target.value === "shell" })}
              className={inputClass}
            >
              <option value="shell">A shell command</option>
              <option value="tool">Another tool</option>
            </select>
          </div>
          {people.length ? (
            <div>
              <label htmlFor="live-explain-as" className={labelClass}>
                As
              </label>
              <PersonSelect
                id="live-explain-as"
                people={people}
                path={path}
                value={form.user}
                onChange={(email) => set({ user: email })}
              />
            </div>
          ) : null}
        </div>
        {form.shell ? (
          <div>
            <label htmlFor="live-explain-command" className={labelClass}>
              Command
            </label>
            <input
              id="live-explain-command"
              value={form.command}
              spellCheck={false}
              placeholder="git push --force && pip install requests"
              onChange={(e) => set({ command: e.target.value })}
              className={cn(inputClass, "font-mono")}
            />
          </div>
        ) : (
          <div className="grid gap-3 sm:grid-cols-[1fr_10rem]">
            <div>
              <label htmlFor="live-explain-tool" className={labelClass}>
                Tool name
              </label>
              <input
                id="live-explain-tool"
                value={form.tool}
                spellCheck={false}
                placeholder="Edit, WebFetch, mcp__tempa__company-docs__search"
                onChange={(e) => set({ tool: e.target.value })}
                className={cn(inputClass, "font-mono")}
              />
            </div>
            <div>
              <label htmlFor="live-explain-type" className={labelClass}>
                When
              </label>
              <select
                id="live-explain-type"
                value={form.type}
                onChange={(e) => set({ type: e.target.value as ExplainForm["type"] })}
                className={inputClass}
              >
                <option value="tool.pre">before the call</option>
                <option value="tool.post">after the call</option>
              </select>
            </div>
            <div className="sm:col-span-2">
              <label htmlFor="live-explain-input" className={labelClass}>
                Input (JSON)
              </label>
              <textarea
                id="live-explain-input"
                value={form.input}
                spellCheck={false}
                onChange={(e) => set({ input: e.target.value })}
                className="h-20 w-full rounded-md border border-line bg-bg-elev p-2 font-mono text-xs text-fg outline-none focus:border-accent"
              />
            </div>
          </div>
        )}
        {note ? <p className="text-xs text-fg-muted">{note}</p> : null}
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
      {result ? (
        <TraceView
          title={`Live (config ${shortSha(result.version)})${result.user ? ` as ${result.user}` : ""}`}
          decision={asSampleDecision(result)}
        />
      ) : null}
    </Card>
  );
}

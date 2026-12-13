/**
 * The live node page's Explain (TEMPA-273): the request for one event and the answer in the shape the draft's
 * trace view shows. Pure, so it is tested without React.
 */
import type { LiveExplain, LiveExplainRequest, SampleDecision, ViewAsPerson } from "./api-types";

export interface ExplainForm {
  shell: boolean;
  command: string;
  tool: string;
  type: "tool.pre" | "tool.post";
  /** The tool input as typed: a JSON object. */
  input: string;
  /** E-mail of the person to explain it for; empty: the node itself. */
  user: string;
}

/** The request for the form, or what is wrong with it. */
export function explainRequest(form: ExplainForm): { body: LiveExplainRequest } | { problem: string } {
  const user = form.user || null;
  if (form.shell) {
    const command = form.command.trim();
    if (!command) return { problem: "Type a command, for example git push --force." };
    return { body: { command, user } };
  }
  const tool = form.tool.trim();
  if (!tool) return { problem: "Type a tool name, for example Edit or WebFetch." };
  let parsed: unknown;
  try {
    parsed = JSON.parse(form.input || "{}");
  } catch {
    parsed = null;
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { problem: 'The input is a JSON object, for example {"file_path": "/workspace/app.py"}.' };
  }
  return { body: { tool, input: parsed as Record<string, unknown>, type: form.type, user } };
}

/** The live answer as a sample decision, for the trace view the draft's explain uses. */
export function asSampleDecision(result: LiveExplain): SampleDecision {
  return {
    ...result.decision,
    node: result.node,
    bundles: result.bundles.map((b) => b.name),
    added: null,
    trace: result.trace,
  };
}

/** The note for viewing a node as someone whose default team is elsewhere; null when it is theirs. */
export function notDefaultTeamNote(person: ViewAsPerson | undefined, node: string): string | null {
  if (!person || person.default_node === node) return null;
  if (!person.default_node) {
    return `${person.email} has no default team: a repo mapped to a node decides which profile they get.`;
  }
  return `This is not ${person.email}'s default team (${person.default_node}): they get this profile only in a repo mapped here.`;
}

/**
 * People for a choice, grouped by where their role is: this node first, then each level above, nearest
 * first. `path` is the node ids from the tenant down to the node.
 */
export function groupPeople(
  people: readonly ViewAsPerson[],
  path: readonly string[],
): { label: string; people: ViewAsPerson[] }[] {
  const node = path[path.length - 1] ?? "";
  const groups = new Map<string, ViewAsPerson[]>();
  for (const p of people) {
    const key = p.via ?? node;
    groups.set(key, [...(groups.get(key) ?? []), p]);
  }
  const depth = (key: string) => (path.includes(key) ? path.indexOf(key) : -1);
  return [...groups.keys()]
    .sort((a, b) => depth(b) - depth(a))
    .map((key) => ({
      label: key === node ? "On this node" : `Inherited from ${key}`,
      people: groups.get(key)!,
    }));
}

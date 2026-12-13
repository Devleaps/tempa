// The server's shell rules on the laptop (TEMPA-123b): `evaluate_bash_rules` (api/policy/evaluation/handlers.py
// and rego.py) and the shell path of `decide` (api/tempa_api/policy_engine.py), ported from the TEMPA-122 spike,
// over the compiled policy module and the tree-sitter parser. Pure apart from the module: no files, no network.
// The parity corpus holds it to the server's answers in CI; change both sides together.
import type { Parser } from "web-tree-sitter";

import type { Decision, DecisionKind } from "../generated/index.js";
import type { PolicyModule } from "./opa.js";
import type { ParsedCommand } from "./parser.js";
import { ParseError, parseCommand } from "./parser.js";

const QUOTED_HEREDOC = /(?<!<)<<(?!<)-?\s*["'][^"']+["']/;
const QUOTED_HEREDOC_REASON =
  "Quoted heredoc delimiters (<< 'EOF' or << \"EOF\") are not allowed.\nUse unquoted delimiters instead (e.g., << EOF).";
export const DEFAULT_POLICY_ID = "tempa/default-decision";

/** The engine's ToolUseEvent, as far as the shell rules read it. */
export interface BashEvent {
  session_id: string;
  source_client: string;
  tool_name: string;
  command: string | null;
  parameters: Record<string, unknown>;
  enabled_bundles: string[];
  workspace_root: string | null;
  cwd: string | null;
  home: string | null;
}

export interface PolicyDecision {
  action: "allow" | "deny" | "ask";
  reason: string | null;
}

export interface BashOutcome {
  decisions: PolicyDecision[];
  guidances: string[];
  /** The parsed command; null when it does not parse (no policy decides it then). */
  parsed: ParsedCommand | null;
  /**
   * The server would have fetched data first: `uv add` and `pip install` look the package up on PyPI (the age
   * rule). The local outcome is what the server decides when PyPI cannot be reached.
   */
  needsServer: boolean;
}

// --- os.path, the Python way (posixpath) -------------------------------------------------------------------

export function normpath(p: string): string {
  if (p === "") return ".";
  const initial = p.startsWith("/") ? (p.startsWith("//") && !p.startsWith("///") ? 2 : 1) : 0;
  const comps: string[] = [];
  for (const c of p.split("/")) {
    if (c === "" || c === ".") continue;
    if (c !== ".." || (!initial && !comps.length) || (comps.length && comps[comps.length - 1] === ".."))
      comps.push(c);
    else if (comps.length) comps.pop();
  }
  return "/".repeat(initial) + comps.join("/") || ".";
}

const isabs = (p: string): boolean => p.startsWith("/");
const join = (a: string, b: string): string => (isabs(b) ? b : !a || a.endsWith("/") ? a + b : `${a}/${b}`);
const rstripSlash = (s: string): string => s.replace(/\/+$/, "");

function relpath(path: string, start: string): string {
  const p = normpath(path).split("/").filter(Boolean);
  const s = normpath(start).split("/").filter(Boolean);
  let i = 0;
  while (i < p.length && i < s.length && p[i] === s[i]) i++;
  const rel = [...Array<string>(s.length - i).fill(".."), ...p.slice(i)];
  return rel.length ? rel.join("/") : ".";
}

function isWithin(path: string, root: string): boolean {
  const p = normpath(path);
  const r = rstripSlash(normpath(root));
  return p === r || p.startsWith(`${r}/`);
}

const isWorkspaceRelative = (p: string): boolean =>
  !p.startsWith("/") && !p.startsWith("~") && !p.split("/").includes("..");

// --- locations ---------------------------------------------------------------------------------------------

interface Location {
  cwd: string | null;
  outside: boolean;
}

const UNKNOWN: Location = { cwd: null, outside: true };
const MAX_LOCATIONS = 8;

function initialLocation(event: BashEvent): Location {
  if (event.workspace_root && event.cwd) {
    const cwd = normpath(event.cwd);
    return { cwd, outside: !isWithin(cwd, event.workspace_root) };
  }
  return { cwd: event.cwd, outside: false };
}

function afterCd(location: Location, event: BashEvent, cd: ParsedCommand): Location {
  if (cd.flags.length || Object.keys(cd.options).length) return UNKNOWN;
  let target = cd.arguments[0] ?? "~";
  if (target === "-" || cd.expanded_words.includes(target)) return UNKNOWN;
  if (target === "~" || target.startsWith("~/")) {
    if (!event.home) return UNKNOWN;
    target = event.home + target.slice(1);
  } else if (target.startsWith("~")) return UNKNOWN;
  const climbs = isabs(target) || target.split("/").includes("..");
  let cwd: string;
  if (isabs(target)) cwd = normpath(target);
  else if (location.cwd) cwd = normpath(join(location.cwd, target));
  else return { cwd: null, outside: location.outside || climbs };
  if (event.workspace_root) return { cwd, outside: !isWithin(cwd, event.workspace_root) };
  return { cwd, outside: location.outside || climbs };
}

/** Python's _unique: dict.fromkeys keeps each location once, at its first position. */
function unique(locations: Location[]): Location[] {
  const byKey = new Map<string, Location>();
  for (const l of locations) {
    const key = `${l.cwd}\u0000${l.outside}`;
    if (!byKey.has(key)) byKey.set(key, l);
  }
  return byKey.size > MAX_LOCATIONS ? [UNKNOWN] : [...byKey.values()];
}

// --- input documents ---------------------------------------------------------------------------------------

function normalizePath(
  path: string,
  workspaceRoot: string | null,
  cwd: string | null,
  home: string | null,
): string {
  if (!path || !workspaceRoot) return path;
  let p = path;
  if (p.startsWith("~")) {
    if (!home) return path;
    if (p === "~" || p.startsWith("~/")) p = home + p.slice(1);
    else return path;
  }
  if (!isabs(p) && !p.split("/").includes("..")) return p;
  let resolved: string;
  if (isabs(p)) resolved = normpath(p);
  else if (cwd) resolved = normpath(join(cwd, p));
  else return p;
  const root = rstripSlash(workspaceRoot);
  if (resolved === root || resolved.startsWith(`${root}/`)) return relpath(resolved, root);
  return p;
}

function outsidePath(path: string, location: Location, workspaceRoot: string | null): string {
  if (!location.cwd) return path;
  const resolved = normpath(join(location.cwd, path));
  if (workspaceRoot && isWithin(resolved, workspaceRoot))
    return relpath(resolved, rstripSlash(workspaceRoot));
  return resolved;
}

function resolvePath(path: string, location: Location, event: BashEvent): string {
  let r = normalizePath(path, event.workspace_root, location.cwd, event.home);
  if (location.outside && r === path && path && !path.startsWith("/") && !path.startsWith("~")) {
    r = outsidePath(path, location, event.workspace_root);
  }
  return r;
}

export function buildInput(
  event: BashEvent,
  parsed: ParsedCommand,
  locations: Location[] = [initialLocation(event)],
): Record<string, unknown> {
  const paths = [
    ...parsed.arguments,
    ...parsed.redirects.map(([, p]) => p),
    ...Object.values(parsed.options),
    ...Object.values(parsed.repeated_options).flat(),
    ...parsed.test_paths,
  ];
  const resolved: Record<string, string> = {};
  for (const p of paths) {
    const candidates = locations.map((l) => resolvePath(p, l, event));
    // A path is only as safe as it is from every possible location
    const r = candidates.find((c) => !isWorkspaceRelative(c)) ?? (candidates[0] as string);
    if (r !== p) resolved[p] = r;
  }
  return {
    event: {
      session_id: event.session_id,
      source_client: event.source_client,
      tool_name: event.tool_name,
      tool_is_bash: true,
      command: event.command,
      parameters: event.parameters,
      enabled_bundles: event.enabled_bundles,
      workspace_root: event.workspace_root,
    },
    parsed: {
      executable: parsed.executable,
      subcommand: parsed.subcommand,
      arguments: parsed.arguments,
      flags: parsed.flags,
      options: parsed.options,
      repeated_options: parsed.repeated_options,
      test_paths: parsed.test_paths,
      redirects: parsed.redirects.map(([op, path]) => ({ op, path })),
      original: event.command,
    },
    resolved_paths: resolved,
    expanded_words: Object.fromEntries(parsed.expanded_words.map((w) => [w, true])),
  };
}

/** The package `_enrich_input` would look up on PyPI for this command, if any. */
export function pypiPackage(parsed: ParsedCommand): string | undefined {
  const firstArgument = parsed.arguments.find((a) => !a.startsWith("-"));
  if (parsed.executable === "uv" && parsed.subcommand === "add") {
    if (firstArgument) return firstArgument;
    for (const flag of ["--dev", "-d", "--group", "--optional"]) {
      const value = parsed.options[flag];
      if (value && !value.startsWith("-")) return value;
    }
    return undefined;
  }
  if (parsed.executable === "pip" && parsed.subcommand === "install") return firstArgument;
  return undefined;
}

/** rego.package_base_name: the bare package name of a requirement word ('"uvicorn[standard]>=0.30"' → uvicorn). */
export function packageBaseName(requirement: string): string {
  const unquoted = requirement.trim().replace(/["']/g, "");
  return unquoted.split(/[[=<>!~;@\s]/, 1)[0] ?? "";
}

/** rego.pypi_unreachable_reason: the server's deny when PyPI cannot answer (#603), word for word. */
export const pypiUnreachableReason = (pkg: string): string =>
  `Tempa could not reach PyPI to check the age of package '${pkg}'. Try again later.`;

// --- result sets -------------------------------------------------------------------------------------------

/** Python's json.dumps(value, sort_keys=True, separators=(", ", ":"), ensure_ascii=False). */
function pythonJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(pythonJson).join(", ")}]`;
  if (value && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) =>
      compareCodePoints(a, b),
    );
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${pythonJson(v)}`).join(", ")}}`;
  }
  return JSON.stringify(value) ?? "null";
}

function compareCodePoints(a: string, b: string): number {
  const x = [...a];
  const y = [...b];
  for (let i = 0; i < Math.min(x.length, y.length); i++) {
    const d = (x[i] as string).codePointAt(0)! - (y[i] as string).codePointAt(0)!;
    if (d) return d;
  }
  return x.length - y.length;
}

/**
 * A rule set's elements in the server's order: a set (`rules contains x if`) comes back as an array, the object
 * form (`rules[x] if`) keyed by each element's JSON; rego.py orders both by the element's sorted-key JSON.
 */
function elements(value: unknown): Record<string, unknown>[] {
  let items: unknown[];
  if (Array.isArray(value)) items = value;
  else if (value && typeof value === "object")
    items = Object.keys(value).map((k) => JSON.parse(k) as unknown);
  else return [];
  return items
    .filter((i): i is Record<string, unknown> => !!i && typeof i === "object" && !Array.isArray(i))
    .map((i) => [pythonJson(i), i] as const)
    .sort(([a], [b]) => compareCodePoints(a, b))
    .map(([, i]) => i);
}

const ACTIONS = new Set(["allow", "deny", "ask"]);

// --- evaluation --------------------------------------------------------------------------------------------

export class EvaluationError extends Error {}

export class LocalEvaluator {
  constructor(
    private readonly module: PolicyModule,
    private readonly parser: Parser,
  ) {}

  private query(bundle: string, rule: string, input: unknown): Record<string, unknown>[] {
    try {
      return elements(this.module.evaluate(`${bundle}/${rule}`, input));
    } catch (err) {
      // The SDK throws plain objects ({message}) for a missing built-in
      const message = (err as { message?: string }).message ?? String(err);
      throw new EvaluationError(`policy evaluation failed in bundle '${bundle}': ${message}`);
    }
  }

  private decisions(bundle: string, input: unknown): PolicyDecision[] {
    const out: PolicyDecision[] = [];
    for (const d of this.query(bundle, "decisions", input)) {
      const action = String(d.action ?? "").toLowerCase();
      if (!ACTIONS.has(action)) continue;
      out.push({
        action: action as PolicyDecision["action"],
        reason: typeof d.reason === "string" ? d.reason : null,
      });
    }
    return out;
  }

  private guidances(bundle: string, input: unknown): string[] {
    return this.query(bundle, "guidances", input)
      .map((g) => g.content)
      .filter((c): c is string => typeof c === "string" && c !== "");
  }

  /** handlers.evaluate_bash_rules: decisions, then guidances; nothing when the command does not parse. */
  bashRules(event: BashEvent): BashOutcome {
    if (event.command && QUOTED_HEREDOC.test(event.command)) {
      return {
        decisions: [{ action: "deny", reason: QUOTED_HEREDOC_REASON }],
        guidances: [],
        parsed: null,
        needsServer: false,
      };
    }
    let parsed: ParsedCommand;
    try {
      parsed = parseCommand(this.parser, event.command ?? "");
    } catch (err) {
      if (err instanceof ParseError)
        return { decisions: [], guidances: [], parsed: null, needsServer: false };
      throw err;
    }
    const run = new Run(this, event);
    const decisions = run.evaluate(parsed);
    const guidances = run.evaluateGuidances(parsed);
    return { decisions, guidances, parsed, needsServer: run.needsServer };
  }

  /** @internal for Run */
  bundleDecisions(bundles: string[], input: unknown): PolicyDecision[] {
    return bundles.flatMap((b) => this.decisions(b, input));
  }

  /** @internal for Run */
  bundleGuidances(bundles: string[], input: unknown): string[] {
    return bundles.flatMap((b) => this.guidances(b, input));
  }
}

/** One evaluate_bash_rules call: walks the tree as RegoEvaluator does, noting what needs the server. */
class Run {
  needsServer = false;

  constructor(
    private readonly evaluator: LocalEvaluator,
    private readonly event: BashEvent,
  ) {}

  private input(parsed: ParsedCommand, locations?: Location[]): unknown {
    const input = buildInput(this.event, parsed, locations);
    if (!pypiPackage(parsed)) return input;
    this.needsServer = true;
    // What the server's rules see when PyPI cannot answer (#603): null, where an unknown package leaves it out
    return { ...input, pypi_metadata: null };
  }

  /** A command is only as allowed as its least-decided segment. */
  evaluate(parsed: ParsedCommand): PolicyDecision[] {
    const segments = this.segments(parsed, [initialLocation(this.event)]);
    const all = segments.flat();
    if (segments.some((s) => !s.length)) return all.filter((d) => d.action !== "allow");
    return all;
  }

  segments(parsed: ParsedCommand, locations: Location[]): PolicyDecision[][] {
    return this.sequence([parsed, ...parsed.chained], locations);
  }

  private sequence(commands: ParsedCommand[], start: Location[]): PolicyDecision[][] {
    const segments: PolicyDecision[][] = [];
    let locations = start;
    let run = [...locations];
    let previous: string | null = null;
    for (const command of commands) {
      if (command.location_unknown_before) locations = [UNKNOWN];
      segments.push(...this.commandSegments(command, locations));
      if (command.executable === "cd" && !command.pipes.length) {
        let moved = locations.map((l) => afterCd(l, this.event, command));
        if (previous === "||") moved = [...moved, ...locations];
        locations = unique(moved);
      }
      if (command.location_unknown_after) locations = [UNKNOWN];
      run.push(...locations);
      if (command.operator !== "&&") {
        locations = unique([...run].reverse());
        run = [...locations];
      }
      previous = command.operator;
    }
    return segments;
  }

  private commandSegments(parsed: ParsedCommand, locations: Location[]): PolicyDecision[][] {
    const segments: PolicyDecision[][] = [];
    if (parsed.group !== null) {
      segments.push(...this.sequence(parsed.group, locations));
    } else {
      const input = this.input(parsed, locations);
      let decisions = this.evaluator.bundleDecisions(this.event.enabled_bundles, input);
      // No PyPI data here: the server's answer when PyPI cannot answer (#603), nothing allowed and a deny last
      const pkg = pypiPackage(parsed);
      if (pkg)
        decisions = [
          ...decisions.filter((d) => d.action !== "allow"),
          { action: "deny", reason: pypiUnreachableReason(packageBaseName(pkg)) },
        ];
      // Outside the workspace or somewhere unknown nothing is allowed (cd itself only moves); deny still is
      if (parsed.executable !== "cd" && locations.some((l) => l.outside))
        decisions = decisions.filter((d) => d.action !== "allow");
      // PATH=. git status runs ./git: no decision, like export PATH=.
      if (parsed.sensitive_assignment) decisions = decisions.filter((d) => d.action !== "allow");
      segments.push(decisions);
    }
    for (const sub of [...parsed.pipes, ...parsed.process_substitutions])
      segments.push(...this.segments(sub, locations));
    return segments;
  }

  evaluateGuidances(parsed: ParsedCommand): string[] {
    const all: string[] = [];
    if (parsed.group === null)
      all.push(...this.evaluator.bundleGuidances(this.event.enabled_bundles, this.input(parsed)));
    for (const sub of [
      ...(parsed.group ?? []),
      ...parsed.chained,
      ...parsed.pipes,
      ...parsed.process_substitutions,
    ])
      all.push(...this.evaluateGuidances(sub));
    return all;
  }
}

// --- the decision ------------------------------------------------------------------------------------------

/** policy_engine._combine: deny > ask > guidance > allow > defer; the first decision of the kind gives the reason. */
export function combine(outcome: Pick<BashOutcome, "decisions" | "guidances">): {
  decision: DecisionKind;
  reason: string | null;
} {
  for (const action of ["deny", "ask"] as const) {
    const match = outcome.decisions.find((d) => d.action === action);
    if (match) return { decision: action, reason: match.reason };
  }
  const allow = outcome.decisions.find((d) => d.action === "allow");
  if (outcome.guidances.length)
    return { decision: allow ? "guidance" : "defer", reason: allow?.reason ?? null };
  if (allow) return { decision: "allow", reason: allow.reason };
  return { decision: "defer", reason: null };
}

export interface ShellDecision {
  decision: Decision;
  needsServer: boolean;
}

/**
 * The shell path of policy_engine.decide for a tool.pre: the combined outcome over all bundles, the profile's
 * default when no rule has an opinion, and the bundles that produce the outcome on their own (policy ids).
 */
export function decideShell(
  evaluator: LocalEvaluator,
  event: BashEvent,
  defaultDecision: "allow" | "deny" | "ask",
  bundleVersion: string,
): ShellDecision {
  const outcome = evaluator.bashRules(event);
  let { decision, reason } = combine(outcome);
  const guidance = outcome.guidances.join("\n\n") || null;
  let policyIds: string[];
  if (decision === "defer") {
    decision = defaultDecision;
    reason ??= `No policy covers this command; the default for this profile is ${decision}.`;
    policyIds = [DEFAULT_POLICY_ID];
  } else {
    const kind = decision;
    policyIds = event.enabled_bundles.filter((name) => {
      const alone = evaluator.bashRules({ ...event, enabled_bundles: [name] });
      if (kind === "deny" || kind === "ask" || kind === "allow")
        return alone.decisions.some((d) => d.action === kind);
      return alone.guidances.length > 0;
    });
  }
  return {
    decision: { decision, reason, guidance, policy_ids: policyIds, bundle_version: bundleVersion },
    needsServer: outcome.needsServer,
  };
}

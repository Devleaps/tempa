// TEMPA-122 spike: evaluate_bash_rules (api/policy/evaluation/handlers.py + rego.py) ported to Node,
// with the policies in build/policy.wasm and the shell parser in parser.mjs. Throwaway port.
import { load } from "./opa.mjs";
import { ParseError, init as initParser, parse } from "./parser.mjs";

const QUOTED_HEREDOC = /(?<!<)<<(?!<)-?\s*["'][^"']+["']/;
// regopy compiles these three rule sets for every package; the wasm only has the ones that exist
const RULES = ["decisions", "guidances", "guidance_activations"];
const PY_PACKAGES = ["universal", "python_uv", "python_pip", "demo_bundles", "helpers", "helpers/bundles"];

// --- os.path, the Python way (posixpath) --------------------------------------------------------------

export function normpath(p) {
  if (p === "") return ".";
  const initial = p.startsWith("/") ? (p.startsWith("//") && !p.startsWith("///") ? 2 : 1) : 0;
  const comps = [];
  for (const c of p.split("/")) {
    if (c === "" || c === ".") continue;
    if (c !== ".." || (!initial && !comps.length) || (comps.length && comps[comps.length - 1] === "..")) comps.push(c);
    else if (comps.length) comps.pop();
  }
  return "/".repeat(initial) + comps.join("/") || ".";
}
const isabs = (p) => p.startsWith("/");
const join = (a, b) => (isabs(b) ? b : !a || a.endsWith("/") ? a + b : `${a}/${b}`);
function relpath(path, start) {
  const p = normpath(path).split("/").filter(Boolean);
  const s = normpath(start).split("/").filter(Boolean);
  let i = 0;
  while (i < p.length && i < s.length && p[i] === s[i]) i++;
  const rel = [...Array(s.length - i).fill(".."), ...p.slice(i)];
  return rel.length ? rel.join("/") : ".";
}
const rstripSlash = (s) => s.replace(/\/+$/, "");

function isWithin(path, root) {
  path = normpath(path);
  root = rstripSlash(normpath(root));
  return path === root || path.startsWith(`${root}/`);
}
const isWorkspaceRelative = (p) => !p.startsWith("/") && !p.startsWith("~") && !p.split("/").includes("..");

// --- locations ---------------------------------------------------------------------------------------

const loc = (cwd, outside) => ({ cwd, outside });
const UNKNOWN = loc(null, true);
const MAX_LOCATIONS = 8;

function initialLocation(event) {
  if (event.workspace_root && event.cwd) {
    const cwd = normpath(event.cwd);
    return loc(cwd, !isWithin(cwd, event.workspace_root));
  }
  return loc(event.cwd ?? null, false);
}

function afterCd(location, event, cd) {
  if (cd.flags.length || Object.keys(cd.options).length) return UNKNOWN;
  let target = cd.arguments.length ? cd.arguments[0] : "~";
  if (target === "-" || cd.expanded_words.includes(target)) return UNKNOWN;
  if (target === "~" || target.startsWith("~/")) {
    if (!event.home) return UNKNOWN;
    target = event.home + target.slice(1);
  } else if (target.startsWith("~")) return UNKNOWN;
  const climbs = isabs(target) || target.split("/").includes("..");
  let cwd;
  if (isabs(target)) cwd = normpath(target);
  else if (location.cwd) cwd = normpath(join(location.cwd, target));
  else return loc(null, location.outside || climbs);
  if (event.workspace_root) return loc(cwd, !isWithin(cwd, event.workspace_root));
  return loc(cwd, location.outside || climbs);
}

/** Python's _unique: dict.fromkeys keeps each location once, at its first position. */
function unique(locations) {
  const byKey = new Map();
  for (const l of locations) {
    const key = `${l.cwd}\u0000${l.outside}`;
    if (!byKey.has(key)) byKey.set(key, l);
  }
  return byKey.size > MAX_LOCATIONS ? [UNKNOWN] : [...byKey.values()];
}

// --- input documents ---------------------------------------------------------------------------------

function normalizePath(path, workspaceRoot, cwd, home) {
  if (!path || !workspaceRoot) return path;
  if (path.startsWith("~")) {
    if (!home) return path;
    if (path === "~" || path.startsWith("~/")) path = home + path.slice(1);
    else return path;
  }
  if (!isabs(path) && !path.split("/").includes("..")) return path;
  let resolved;
  if (isabs(path)) resolved = normpath(path);
  else if (cwd) resolved = normpath(join(cwd, path));
  else return path;
  const root = rstripSlash(workspaceRoot);
  if (resolved === root || resolved.startsWith(`${root}/`)) return relpath(resolved, root);
  return path;
}

function outsidePath(path, location, workspaceRoot) {
  if (!location.cwd) return path;
  const resolved = normpath(join(location.cwd, path));
  if (workspaceRoot && isWithin(resolved, workspaceRoot)) return relpath(resolved, rstripSlash(workspaceRoot));
  return resolved;
}

function resolvePath(path, location, event) {
  let r = normalizePath(path, event.workspace_root, location.cwd, event.home);
  if (location.outside && r === path && path && !path.startsWith("/") && !path.startsWith("~")) {
    r = outsidePath(path, location, event.workspace_root);
  }
  return r;
}

export function buildInput(event, parsed, locations = [initialLocation(event)]) {
  const paths = [
    ...parsed.arguments,
    ...parsed.redirects.map(([, p]) => p),
    ...Object.values(parsed.options),
    ...Object.values(parsed.repeated_options).flat(),
    ...parsed.test_paths,
  ];
  const resolved = {};
  for (const p of paths) {
    const candidates = locations.map((l) => resolvePath(p, l, event));
    const r = candidates.find((c) => !isWorkspaceRelative(c)) ?? candidates[0];
    if (r !== p) resolved[p] = r;
  }
  return {
    event: {
      session_id: event.session_id,
      source_client: event.source_client,
      tool_name: event.tool_name,
      tool_is_bash: event.tool_is_bash,
      command: event.command,
      parameters: event.parameters ?? {},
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

// --- evaluation --------------------------------------------------------------------------------------

export class LocalEvaluator {
  /** `files`: { policy: bytes of policy.wasm, bash, runtime } for a bundle; defaults to build/ and node_modules. */
  static async create(files = {}) {
    const [policy] = await Promise.all([load(files.policy), initParser(files)]);
    return new LocalEvaluator(policy);
  }

  constructor(policy) {
    this.policy = policy;
    this.queries = []; // what was asked, for comparing with the Python side
  }

  query(bundle, rule, input) {
    const entrypoint = `${bundle}/${rule}`;
    if (!PY_PACKAGES.includes(bundle)) return [];
    this.queries.push({ entrypoint, input });
    if (!(entrypoint in this.policy.entrypoints)) return [];
    const out = this.policy.evaluate(input, entrypoint);
    if (!out.length) return [];
    const value = out[0].result;
    return Array.isArray(value) ? value : Object.keys(value ?? {}).map((k) => JSON.parse(k));
  }

  decisions(bundle, input) {
    return this.query(bundle, "decisions", input)
      .filter((d) => ["allow", "deny", "ask"].includes(String(d.action ?? "").toLowerCase()))
      .map((d) => ({ action: d.action.toLowerCase(), reason: d.reason ?? null }));
  }

  guidances(bundle, input) {
    return this.query(bundle, "guidances", input)
      .filter((g) => g.content)
      .map((g) => ({ content: g.content }));
  }

  evaluate(event, parsed, bundles) {
    const segments = this.evaluateSegments(event, parsed, bundles);
    const all = segments.flat();
    if (segments.some((s) => !s.length)) return all.filter((d) => d.action !== "allow");
    return all;
  }

  evaluateSegments(event, parsed, bundles, locations = [initialLocation(event)]) {
    return this.evaluateSequence(event, [parsed, ...parsed.chained], bundles, locations);
  }

  evaluateSequence(event, commands, bundles, locations) {
    const segments = [];
    let run = [...locations];
    let previous = null;
    for (const command of commands) {
      if (command.location_unknown_before) locations = [UNKNOWN];
      segments.push(...this.evaluateCommandSegments(event, command, bundles, locations));
      if (command.executable === "cd" && !command.pipes.length) {
        let moved = locations.map((l) => afterCd(l, event, command));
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

  evaluateCommandSegments(event, parsed, bundles, locations) {
    const segments = [];
    if (parsed.group !== null) {
      segments.push(...this.evaluateSequence(event, parsed.group, bundles, locations));
    } else {
      const input = buildInput(event, parsed, locations);
      let decisions = bundles.flatMap((b) => this.decisions(b, input));
      if (parsed.executable !== "cd" && locations.some((l) => l.outside)) {
        decisions = decisions.filter((d) => d.action !== "allow");
      }
      if (parsed.sensitive_assignment) decisions = decisions.filter((d) => d.action !== "allow");
      segments.push(decisions);
    }
    for (const sub of [...parsed.pipes, ...parsed.process_substitutions]) {
      segments.push(...this.evaluateSegments(event, sub, bundles, locations));
    }
    return segments;
  }

  evaluateGuidances(event, parsed, bundles) {
    const all = [];
    if (parsed.group === null) {
      const input = buildInput(event, parsed);
      for (const b of bundles) all.push(...this.guidances(b, input));
    }
    for (const sub of [...(parsed.group ?? []), ...parsed.chained, ...parsed.pipes, ...parsed.process_substitutions]) {
      all.push(...this.evaluateGuidances(event, sub, bundles));
    }
    return all;
  }

  /** handlers.evaluate_bash_rules: decisions, then guidances; nothing when the command does not parse. */
  bashRules(event) {
    if (event.command && QUOTED_HEREDOC.test(event.command)) {
      return {
        decisions: [
          {
            action: "deny",
            reason:
              "Quoted heredoc delimiters (<< 'EOF' or << \"EOF\") are not allowed.\nUse unquoted delimiters instead (e.g., << EOF).",
          },
        ],
        guidances: [],
      };
    }
    let parsed;
    try {
      parsed = parse(event.command ?? "");
    } catch (err) {
      if (err instanceof ParseError) return { decisions: [], guidances: [], parseError: err.message };
      throw err;
    }
    return {
      decisions: this.evaluate(event, parsed, event.enabled_bundles),
      guidances: this.evaluateGuidances(event, parsed, event.enabled_bundles),
    };
  }
}

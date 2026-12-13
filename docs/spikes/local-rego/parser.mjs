// TEMPA-122 spike, question 3: api/policy/evaluation/parser.py ported onto tree-sitter-bash (WASM).
// Produces the same ParsedCommand tree as the Python BashCommandParser (bashlex), field for field.
// Throwaway: a straight port to measure fidelity, not production code.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";

import { Language, Parser } from "web-tree-sitter";

const require = createRequire(import.meta.url);

export class ParseError extends Error {}

const MAX_STATEMENTS = 200;
const MAX_FOR_ITEMS = 20;
const UNESCAPED_SUBSTITUTION = /(?<!\\)(?:\\\\)*(?:\$\(|`)/;
const NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;
const NAME_PREFIX = /^[A-Za-z_][A-Za-z0-9_]*/;
const UNSAFE_VALUE_CHARS = new Set([" ", "\t", "\n", "*", "?", "["]);
const DECLARING = new Set(["export", "declare", "typeset", "local", "readonly"]);
const ASSIGNING = new Set(["read", "mapfile", "readarray", "getopts", "let", "unset", "printf"]);
const ENV_REPLACING = new Set(["source", ".", "eval"]);
const SHELL_BEHAVIOUR_VARS = ["IFS", "HOME", "CDPATH"];
const SENSITIVE_VARS = new Set(
  "BASH_ENV ENV IFS HOME SHELLOPTS BASHOPTS PROMPT_COMMAND NODE_OPTIONS PYTHONSTARTUP PYTHONHOME PERL5OPT RUBYOPT JAVA_TOOL_OPTIONS PAGER EDITOR VISUAL SSH_ASKPASS SUDO_ASKPASS MANPAGER LESSOPEN LESSCLOSE BROWSER PS1 PS4 ZDOTDIR PERL5LIB RUBYLIB".split(
    " ",
  ),
);
const SENSITIVE_VAR_PREFIXES = ["LD_", "DYLD_", "GIT_"];
const SUBCOMMAND_EXECUTABLES = new Set(
  "git docker podman kubectl terraform terragrunt gh az gcloud aws npm pip uv cargo ruff mypy black pytest vale".split(" "),
);
const TEST_UNARY_FILE_OPS = new Set("-a -e -f -d -r -w -x -s -L -h -p -S -b -c -g -u -k -O -G -N".split(" "));
const TEST_BINARY_FILE_OPS = new Set(["-nt", "-ot", "-ef"]);
const TEST_EXPRESSION_STARTS = new Set(["!", "(", "-a", "-o"]);

// Argument nodes: everything tree-sitter-bash puts where bashlex has a word
const WORD_TYPES = new Set([
  "word",
  "string",
  "raw_string",
  "ansi_c_string",
  "translated_string",
  "concatenation",
  "simple_expansion",
  "expansion",
  "command_substitution",
  "process_substitution",
  "number",
  "brace_expression",
]);
// Kept verbatim in a word's value, as bashlex does: the shell expands them later
const VERBATIM = new Set(["command_substitution", "process_substitution", "expansion", "simple_expansion"]);
const REDIRECT_TYPES = new Set(["file_redirect", "heredoc_redirect", "herestring_redirect"]);
const SEPARATORS = new Set([";", "&", "\n", "&&", "||", ";;"]);

export function isSensitiveVariable(name) {
  return name.includes("PATH") || SENSITIVE_VAR_PREFIXES.some((p) => name.startsWith(p)) || SENSITIVE_VARS.has(name);
}

export function fileTestOperands(words) {
  if (words.length && words[words.length - 1] === "]") words = words.slice(0, -1);
  const paths = [];
  words.forEach((word, i) => {
    const hasNext = i + 1 < words.length;
    const startsExpression = i === 0 || TEST_EXPRESSION_STARTS.has(words[i - 1]);
    if (TEST_UNARY_FILE_OPS.has(word) && hasNext) {
      if (word !== "-a" || startsExpression) paths.push(words[i + 1]);
    } else if (TEST_BINARY_FILE_OPS.has(word) && hasNext && i > 0) {
      paths.push(words[i - 1], words[i + 1]);
    }
  });
  return paths;
}

function parsedCommand(fields) {
  return {
    executable: "",
    subcommand: null,
    arguments: [],
    flags: [],
    options: {},
    repeated_options: {},
    redirects: [],
    pipes: [],
    chained: [],
    process_substitutions: [],
    expanded_words: [],
    test_paths: [],
    group: null,
    operator: null,
    location_unknown_before: false,
    location_unknown_after: false,
    sensitive_assignment: false,
    ...fields,
  };
}

class Context {
  constructor(original, env, budget, conditional = false, inCompound = false) {
    Object.assign(this, { original, env, budget, conditional, inCompound });
  }
  subshell() {
    return new Context(this.original, new Map(this.env), this.budget, false, false);
  }
  withConditional(conditional, inCompound = this.inCompound) {
    return new Context(this.original, this.env, this.budget, conditional, inCompound);
  }
  assign(word, value) {
    const name = word.split("=", 1)[0];
    const match = NAME_PREFIX.exec(name);
    if (!match) return;
    if (match[0] !== name || this.conditional) value = null;
    this.env.set(match[0], value);
  }
  forgetAll() {
    this.env.clear();
    for (const name of SHELL_BEHAVIOUR_VARS) this.env.set(name, null);
  }
  spend() {
    this.budget[0] -= 1;
    if (this.budget[0] < 0) throw new ParseError("Command too large for policy validation");
  }
}

// --- tree helpers --------------------------------------------------------------------------------------

const children = (n) => {
  const out = [];
  for (let i = 0; i < n.childCount; i++) out.push(n.child(i));
  return out;
};

function* walk(node) {
  yield node;
  for (const c of children(node)) yield* walk(c);
}

/** The value bashlex gives a word: quotes and backslashes removed, expansions kept as written. */
function wordValue(node, original) {
  const verbatim = [];
  for (const n of walk(node)) {
    if (n !== node && VERBATIM.has(n.type) && !verbatim.some(([s, e]) => n.startIndex >= s && n.endIndex <= e)) {
      verbatim.push([n.startIndex, n.endIndex]);
    }
  }
  if (VERBATIM.has(node.type)) return original.slice(node.startIndex, node.endIndex);
  let out = "";
  let i = node.startIndex;
  const end = node.endIndex;
  let quote = null; // '"' inside double quotes
  while (i < end) {
    const range = verbatim.find(([s]) => s === i);
    if (range) {
      out += original.slice(range[0], range[1]);
      i = range[1];
      continue;
    }
    const c = original[i];
    if (quote === '"') {
      if (c === '"') quote = null;
      else if (c === "\\" && i + 1 < end && '"\\$`\n'.includes(original[i + 1])) {
        if (original[i + 1] !== "\n") out += original[i + 1];
        i++;
      } else out += c;
    } else if (c === "'") {
      const close = original.indexOf("'", i + 1);
      out += original.slice(i + 1, close);
      i = close;
    } else if (c === "$" && original[i + 1] === "'") {
      // bashlex reads $'...' as a parameter: $ plus the text without backslashes, never decoded
      const close = original.indexOf("'", i + 2);
      out += `$${original.slice(i + 2, close).replace(/\\(.)/g, "$1")}`;
      i = close;
    } else if (c === '"') quote = '"';
    else if (c === "\\" && i + 1 < end) {
      if (original[i + 1] !== "\n") out += original[i + 1];
      i++;
    } else out += c;
    i++;
  }
  return out;
}

function commandWords(node, original) {
  // First word and the plain words of a command-like node (for _assigned_names and _contains_cd)
  if (node.type === "command") {
    return children(node)
      .filter((c) => c.type === "command_name" || (WORD_TYPES.has(c.type) && node.fieldNameForChild(children(node).indexOf(c)) === "argument"))
      .map((c) => wordValue(c.type === "command_name" ? c.child(0) : c, original));
  }
  if (node.type === "declaration_command" || node.type === "unset_command") {
    return children(node).map((c) => (c.isNamed ? wordValue(c, original) : c.type));
  }
  return [];
}

function assignedNames(nodes, original) {
  const names = new Set();
  for (const root of nodes) {
    for (const n of walk(root)) {
      if (n.type === "variable_assignment") names.add(original.slice(n.startIndex, n.endIndex).split("=", 1)[0]);
      else if (n.type === "for_statement") names.add(n.childForFieldName("variable").text);
      else if (n.type === "command" || n.type === "declaration_command" || n.type === "unset_command") {
        const words = commandWords(n, original);
        if (!words.length) continue;
        if (ENV_REPLACING.has(words[0])) return null;
        if (DECLARING.has(words[0]) || ASSIGNING.has(words[0])) for (const w of words.slice(1)) names.add(w.split("=", 1)[0]);
      }
    }
  }
  const out = new Set();
  for (const name of names) {
    const m = NAME_PREFIX.exec(name);
    if (m) out.add(m[0]);
  }
  return out;
}

function knownOutput(command) {
  if (
    command.executable === "echo" &&
    !command.flags.length &&
    !Object.keys(command.options).length &&
    !command.redirects.length &&
    !command.expanded_words.length &&
    !command.chained.length &&
    !command.pipes.length &&
    !command.process_substitutions.length
  ) {
    return command.arguments.join(" ");
  }
  return null;
}

function containsCd(node, original) {
  for (const n of walk(node)) {
    if (n.type === "command") {
      const words = commandWords(n, original);
      if (words[0] === "cd") return true;
    }
  }
  return false;
}

const movesCwd = (node, statements, original) =>
  containsCd(node, original) || statements.some((s) => s.executable === "cd" && !s.pipes.length);

// --- the parser ---------------------------------------------------------------------------------------

let parser;

/** `files` lets a bundle point at its own copies: { bash: path of tree-sitter-bash.wasm, runtime: dir of web-tree-sitter.wasm } */
export async function init(files = {}) {
  if (parser) return parser;
  await Parser.init(files.runtime ? { locateFile: (name) => `${files.runtime}/${name}` } : undefined);
  const wasm = readFileSync(files.bash ?? require.resolve("tree-sitter-bash/tree-sitter-bash.wasm"));
  const bash = await Language.load(wasm);
  parser = new Parser();
  parser.setLanguage(bash);
  return parser;
}

const HEREDOC = /(?<!<)<<(?!<)(-?)[ \t]*(\\?[A-Za-z0-9_.-]+)/g;
const HEREDOC_PLACEHOLDER = /^__HEREDOC_(\d+)__$/;
let heredocs = [];
let extraRedirects = new Map();

/**
 * tree-sitter-bash mis-parses here-documents followed by more redirects, a pipe or && on the same line
 * (the rest of the line, or the body, ends up inside the heredoc_redirect). Cut the bodies out first, as
 * the shell reads them, and leave a placeholder redirect: `cat << EOF > x` becomes `cat < __HEREDOC_0__ > x`.
 */
function cutHeredocs(command) {
  heredocs = [];
  const lines = command.split("\n");
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    const pending = [];
    const line = lines[i].replace(HEREDOC, (match, dash, delimiter, offset, whole) => {
      const before = whole.slice(0, offset);
      if ((before.split("'").length - 1) % 2 || (before.split('"').length - 1) % 2) return match; // quoted
      pending.push({ op: `<<${dash}`, delimiter: delimiter.replace(/^\\/, ""), dash: !!dash });
      heredocs.push(pending[pending.length - 1]);
      return `< __HEREDOC_${heredocs.length - 1}__`;
    });
    out.push(line);
    for (const doc of pending) {
      const body = [];
      for (i++; i < lines.length; i++) {
        const candidate = doc.dash ? lines[i].replace(/^\t+/, "") : lines[i];
        if (candidate === doc.delimiter) break;
        body.push(lines[i]);
      }
      if (i >= lines.length) {
        throw new ParseError(`Command too complex for policy validation: here-document delimited by end-of-file`);
      }
      if (UNESCAPED_SUBSTITUTION.test(body.join("\n"))) {
        throw new ParseError("Command substitution in here-document not supported");
      }
    }
  }
  return out.join("\n");
}

export function parse(command) {
  if (!command || !command.trim()) throw new ParseError("Empty command");
  const text = cutHeredocs(command);
  extraRedirects = new Map();
  const tree = parser.parse(text);
  try {
    const root = tree.rootNode;
    if (root.hasError) throw new ParseError("Command too complex for policy validation: syntax error");
    const ctx = new Context(text, new Map(), [MAX_STATEMENTS]);
    const statements = sequence(children(root), ctx, true);
    return sequenceNode(statements);
  } finally {
    tree.delete();
  }
}

function sequenceNode(statements) {
  if (!statements.length) return parsedCommand({ group: [] });
  const [first, ...rest] = statements;
  first.chained = rest;
  return first;
}

const group = (statements) => parsedCommand({ group: statements });

/**
 * Statements and separators in order (a program, a body, a flattened `list`): Python's _list_statements.
 * At the top level a newline separates two bashlex nodes, so it sets no operator.
 */
function sequence(nodes, ctx, topLevel = false) {
  const flat = [];
  const flatten = (n) => {
    if (n.type === "list") children(n).forEach(flatten);
    else flat.push(n);
  };
  nodes.forEach(flatten);
  const statements = [];
  let conditional = false;
  flat.forEach((part, i) => {
    if (!part.isNamed) {
      if (SEPARATORS.has(part.type)) conditional = part.type === "&&" || part.type === "||";
      return;
    }
    if (part.type === "comment") return;
    const next = flat[i + 1];
    let op = next && !next.isNamed && SEPARATORS.has(next.type) ? next.type : null;
    if (op === "\n" && topLevel) op = null;
    let partStatements;
    if (op === "&") {
      partStatements = [group(statementsOf(part, ctx.subshell()))];
    } else {
      partStatements = statementsOf(part, ctx.withConditional(ctx.conditional || conditional));
    }
    if (partStatements.length && partStatements[partStatements.length - 1].operator === null) {
      partStatements[partStatements.length - 1].operator = op;
    }
    statements.push(...partStatements);
  });
  return statements;
}

const COMMAND_TYPES = new Set(["command", "declaration_command", "unset_command", "test_command"]);
const COMPOUND_TYPES = new Set(["subshell", "compound_statement", "for_statement", "while_statement", "if_statement"]);

function statementsOf(node, ctx) {
  switch (node.type) {
    case "list":
      return sequence([node], ctx);
    case "pipeline":
      return [pipeline(node, ctx)];
    case "negated_command": {
      const inner = children(node).filter((c) => c.isNamed);
      const statements = inner.flatMap((c) => statementsOf(c, ctx));
      return statements.length === 1 ? statements : [group(statements)];
    }
    case "redirected_statement": {
      const body = node.childForFieldName("body");
      const redirects = children(node).filter((c) => REDIRECT_TYPES.has(c.type));
      if (body && COMPOUND_TYPES.has(body.type)) throw new ParseError("Redirects on compound commands not supported");
      if (body && (body.type === "list" || body.type === "pipeline" || body.type === "negated_command")) {
        // tree-sitter-bash reads `a && b > f` as `(a && b) > f`; the shell gives the redirect to b
        const last = rightmost(body);
        extraRedirects.set(last.id, [...redirects, ...(extraRedirects.get(last.id) ?? [])]);
        return statementsOf(body, ctx);
      }
      return [parseCommand(body, ctx, [...redirects, ...(extraRedirects.get(node.id) ?? [])])];
    }
    case "variable_assignment":
    case "variable_assignments":
      return [parseCommand(node, ctx, [])];
    case "subshell":
      return [group(sequence(children(node).slice(1, -1), ctx.subshell()))];
    case "compound_statement":
      return sequence(children(node).slice(1, -1), ctx);
    case "for_statement":
      return forStatements(node, ctx);
    case "while_statement":
    case "if_statement":
      return conditionalStatements(node, ctx);
    case "function_definition":
      throw new ParseError("Unsupported node in list: function");
    case "case_statement":
    case "c_style_for_statement":
      throw new ParseError(`Compound command not supported: ${node.type}`);
    default:
      if (COMMAND_TYPES.has(node.type)) return [parseCommand(node, ctx, [])];
      throw new ParseError(`Unsupported node kind: ${node.type}`);
  }
}

function rightmost(node) {
  if (node.type === "list" || node.type === "pipeline" || node.type === "negated_command") {
    const named = children(node).filter((c) => c.isNamed && c.type !== "comment");
    return rightmost(named[named.length - 1]);
  }
  if (COMPOUND_TYPES.has(node.type)) throw new ParseError("Redirects on compound commands not supported");
  return node;
}

function pipeline(node, ctx) {
  const elements = children(node).filter((c) => c.isNamed && c.type !== "comment");
  if (!elements.length) throw new ParseError("Empty pipeline");
  const commands = elements.map((element) => {
    const statements = statementsOf(element, ctx.subshell());
    return statements.length === 1 ? statements[0] : group(statements);
  });
  const [first, ...rest] = commands;
  first.pipes = rest;
  return first;
}

function enterConditional(node, ctx) {
  const names = assignedNames([node], ctx.original);
  if (names === null) ctx.forgetAll();
  else for (const name of names) ctx.env.set(name, null);
  return ctx.withConditional(true, true);
}

/** while/until/if: every condition and branch, flattened in order. */
function conditionalStatements(node, ctx) {
  const inner = enterConditional(node, ctx);
  const parts = [];
  const collect = (n) => {
    for (const c of children(n)) {
      if (c.type === "do_group" || c.type === "elif_clause" || c.type === "else_clause") collect(c);
      else if (c.isNamed || SEPARATORS.has(c.type)) parts.push(c);
    }
  };
  collect(node);
  const statements = sequence(parts, inner);
  if (node.type !== "if_statement" && statements.length && movesCwd(node, statements, ctx.original)) {
    statements[0].location_unknown_before = true;
  }
  return statements;
}

function forStatements(node, ctx) {
  const variable = node.childForFieldName("variable").text;
  const all = children(node);
  const hasIn = all.some((c) => c.type === "in");
  const words = hasIn ? all.filter((c, i) => node.fieldNameForChild(i) === "value") : [];
  const bodyNode = node.childForFieldName("body");
  const body = children(bodyNode).filter((c) => c.type !== "do" && c.type !== "done");

  const statements = [];
  const items = [];
  let literal = hasIn;
  const substitutions = [];
  for (const w of words) {
    const { value, expanded, subs } = word(w, ctx);
    substitutions.push(...subs);
    const raw = ctx.original.slice(w.startIndex, w.endIndex);
    if (expanded || [..."*?[{~"].some((c) => raw.includes(c))) literal = false;
    if (value !== null) items.push(value);
  }
  if (substitutions.length) {
    ctx.spend();
    statements.push(parsedCommand({ group: [], process_substitutions: substitutions }));
  }
  const bodyNames = assignedNames(body, ctx.original);
  const reassigned = bodyNames === null || bodyNames.has(variable);
  const inner = enterConditional(node, ctx);
  if (literal && !reassigned && items.length > 0 && items.length <= MAX_FOR_ITEMS) {
    for (const item of items) {
      inner.env.set(variable, item);
      statements.push(...sequence(body, inner));
    }
  } else {
    inner.env.set(variable, null);
    const bodyStatements = sequence(body, inner);
    if (bodyStatements.length && movesCwd(node, bodyStatements, ctx.original)) {
      bodyStatements[0].location_unknown_before = true;
    }
    statements.push(...bodyStatements);
  }
  inner.env.set(variable, null);
  return statements;
}

/** Python's _word: the value after expansion, whether it is unknown, and the substitutions it runs. */
function word(node, ctx) {
  const value = wordValue(node, ctx.original);
  const substitutions = [];
  const spans = [];
  const visit = (n) => {
    if (n.type === "command_substitution") {
      const sub = substitution(n, ctx);
      substitutions.push(sub);
      spans.push([n.startIndex, n.endIndex, knownOutput(sub)]);
      return;
    }
    if (n.type === "process_substitution") {
      substitutions.push(substitution(n, ctx));
      return;
    }
    if (n.type === "arithmetic_expansion") throw new ParseError("Command too complex for policy validation: arithmetic expansion");
    if (n.type === "simple_expansion" || n.type === "expansion") {
      const name =
        n.type === "simple_expansion"
          ? ctx.original.slice(n.startIndex + 1, n.endIndex)
          : ctx.original.slice(n.startIndex + 2, n.endIndex - 1);
      const known = NAME.test(name) && ctx.env.has(name) ? ctx.env.get(name) : null;
      spans.push([n.startIndex, n.endIndex, known]);
      return;
    }
    if (n.type === "ansi_c_string") {
      // never decoded (cat $'\x2fetc/passwd'): an unknown value, as for bashlex
      spans.push([n.startIndex, n.endIndex, null]);
      return;
    }
    if (n.type === "raw_string") {
      // bashlex quirk, copied: '$R'/x still counts as an expansion of $R
      if (/\$[A-Za-z_{]/.test(n.text)) spans.push([n.startIndex, n.endIndex, null]);
      return;
    }
    children(n).forEach(visit);
  };
  visit(node);
  // ~ at the start of an unquoted word is $HOME, which the command itself changed
  if (ctx.env.has("HOME") && ctx.original[node.startIndex] === "~") spans.unshift([node.startIndex, node.startIndex + 1, null]);

  if (!spans.length) return { value, expanded: false, subs: substitutions };
  spans.sort((a, b) => a[0] - b[0]);
  const substituted = substitute(node, spans, ctx);
  if (substituted === null) return { value, expanded: true, subs: substitutions };
  if (substituted === "" && !ctx.original.slice(node.startIndex, node.endIndex).includes('"')) {
    return { value: null, expanded: false, subs: substitutions };
  }
  return { value: substituted, expanded: false, subs: substitutions };
}

function substitute(node, spans, ctx) {
  const raw = ctx.original.slice(node.startIndex, node.endIndex);
  if (raw.includes("'") || raw.includes("\\") || ctx.env.has("IFS")) return null;
  let result = "";
  let cursor = node.startIndex;
  for (const [start, end, value] of spans) {
    if (value === null || [...value].some((c) => UNSAFE_VALUE_CHARS.has(c))) return null;
    result += ctx.original.slice(cursor, start) + value;
    cursor = end;
  }
  result += ctx.original.slice(cursor, node.endIndex);
  return result.replaceAll('"', "");
}

function substitution(node, ctx) {
  const body = children(node).slice(1, -1);
  return sequenceNode(sequence(body, ctx.subshell()));
}

function redirectOperator(node) {
  return children(node).find((c) => !c.isNamed)?.type ?? ">";
}

/** The parts of a command-like node in order: words, prefix assignments and redirects. */
function commandParts(node, ctx) {
  const parts = [];
  const all = children(node);
  if (node.type === "variable_assignment") return [{ kind: "assignment", node }];
  if (node.type === "variable_assignments") return all.filter((c) => c.isNamed).map((c) => ({ kind: "assignment", node: c }));
  if (node.type === "test_command") {
    const leaves = [];
    const collect = (n) => {
      if (WORD_TYPES.has(n.type)) leaves.push({ kind: "word", node: n });
      else if (n.childCount === 0 || n.type === "test_operator") leaves.push({ kind: "literal", value: n.text });
      else children(n).forEach(collect);
    };
    collect(node);
    return leaves;
  }
  all.forEach((c, i) => {
    const field = node.fieldNameForChild(i);
    if (c.type === "variable_assignment" && node.type === "command") parts.push({ kind: "assignment", node: c });
    else if (c.type === "command_name") parts.push({ kind: "word", node: c.child(0) });
    else if (REDIRECT_TYPES.has(c.type)) parts.push({ kind: "redirect", node: c });
    else if (!c.isNamed && (node.type === "declaration_command" || node.type === "unset_command")) {
      parts.push({ kind: "literal", value: c.type });
    } else if (c.type === "variable_assignment" || c.type === "variable_name") parts.push({ kind: "word", node: c });
    else if (WORD_TYPES.has(c.type) && (field === "argument" || node.type !== "command")) parts.push({ kind: "word", node: c });
    else if (c.type === "comment") {
      // ignored
    } else if (c.isNamed) throw new ParseError(`Unsupported part: ${c.type}`);
  });
  return parts;
}

function parseCommandNode(node, ctx, redirectNodes) {
  ctx.spend();
  if (node && redirectNodes.length === 0) redirectNodes = extraRedirects.get(node.id) ?? [];
  const parts = [];
  const redirects = [];
  const processSubstitutions = [];
  const expandedWords = [];
  const assignments = [];

  const items = node ? commandParts(node, ctx) : [];
  for (const r of redirectNodes) items.push({ kind: "redirect", node: r });

  for (const part of items) {
    if (part.kind === "literal") {
      parts.push(part.value);
    } else if (part.kind === "word") {
      const { value, expanded, subs } = word(part.node, ctx);
      processSubstitutions.push(...subs);
      if (value === null) continue;
      if (expanded) expandedWords.push(value);
      parts.push(value);
    } else if (part.kind === "assignment") {
      const { value, expanded, subs } = word(part.node, ctx);
      processSubstitutions.push(...subs);
      assignments.push([value, expanded]);
    } else if (part.kind === "redirect") {
      const r = part.node;
      const op = redirectOperator(r);
      if (r.type === "heredoc_redirect") {
        const body = children(r).find((c) => c.type === "heredoc_body");
        if (body && UNESCAPED_SUBSTITUTION.test(body.text)) {
          throw new ParseError("Command substitution in here-document not supported");
        }
        const start = children(r).find((c) => c.type === "heredoc_start");
        redirects.push([op, start ? start.text : ""]);
        continue;
      }
      const destination = r.childForFieldName("destination") ?? children(r).find((c) => WORD_TYPES.has(c.type));
      if (!destination) continue;
      if ((op === ">&" || op === "<&") && /^(\d+|-)$/.test(destination.text)) continue; // a file descriptor
      const heredoc = op === "<" && HEREDOC_PLACEHOLDER.exec(destination.text);
      if (heredoc) {
        const doc = heredocs[Number(heredoc[1])];
        redirects.push([doc.op, doc.delimiter]);
        continue;
      }
      let { value: target, expanded, subs } = word(destination, ctx);
      processSubstitutions.push(...subs);
      if (target === null) {
        target = destination.text;
        expanded = true;
      }
      redirects.push([op, target]);
      if (expanded) expandedWords.push(target);
    }
  }

  if (!parts.length) {
    for (const [value, expanded] of assignments) ctx.assign(value, expanded ? null : value.split("=").slice(1).join("="));
    const sensitive = assignments.some(([value]) => value && isSensitiveVariable(value.split("=", 1)[0]));
    return parsedCommand({
      group: redirects.length || sensitive ? null : [],
      sensitive_assignment: sensitive,
      redirects,
      process_substitutions: processSubstitutions,
    });
  }

  const [executable, ...remaining] = parts;
  trackAssignments(executable, remaining, expandedWords, ctx);

  let subcommand = null;
  const args = [];
  const flags = [];
  const options = {};
  const repeated = {};
  const setOption = (key, value) => {
    if (key in options) (repeated[key] ??= []).push(options[key]);
    options[key] = value;
  };
  for (let i = 0; i < remaining.length; i++) {
    const part = remaining[i];
    if (part.startsWith("-")) {
      if (part.includes("=")) {
        const eq = part.indexOf("=");
        const key = part.slice(0, eq);
        const value = part.slice(eq + 1);
        setOption(key, value);
        if (expandedWords.includes(part)) expandedWords.push(value);
      } else if (i + 1 < remaining.length && !remaining[i + 1].startsWith("-")) {
        setOption(part, remaining[i + 1]);
        i++;
      } else flags.push(part);
    } else if (!subcommand && !args.length && isLikelySubcommand(executable, part)) subcommand = part;
    else args.push(part);
  }

  const prefixNames = new Set(assignments.filter(([v]) => v).map(([v]) => v.split("=", 1)[0]));
  return parsedCommand({
    executable,
    subcommand,
    arguments: args,
    flags,
    options,
    repeated_options: repeated,
    redirects,
    process_substitutions: processSubstitutions,
    expanded_words: expandedWords,
    test_paths: executable === "test" || executable === "[" ? fileTestOperands(remaining) : [],
    location_unknown_after:
      executable === "cd" &&
      (ctx.inCompound || ctx.env.has("HOME") || ctx.env.has("CDPATH") || prefixNames.has("HOME") || prefixNames.has("CDPATH")),
    sensitive_assignment: [...prefixNames].some(isSensitiveVariable),
  });
}

const parseCommand = parseCommandNode;

function trackAssignments(executable, words, expanded, ctx) {
  if (ENV_REPLACING.has(executable)) ctx.forgetAll();
  else if (DECLARING.has(executable)) {
    const withFlags = words.some((w) => w.startsWith("-"));
    for (const w of words) {
      if (w.includes("=")) {
        const known = !withFlags && !expanded.includes(w);
        ctx.assign(w, known ? w.split("=").slice(1).join("=") : null);
      }
    }
  } else if (ASSIGNING.has(executable)) for (const w of words) ctx.assign(w, null);
}

function isLikelySubcommand(executable, word) {
  return SUBCOMMAND_EXECUTABLES.has(executable) && !word.includes("/") && !word.includes(".");
}

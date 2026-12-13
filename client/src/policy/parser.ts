// The server's shell parser (api/policy/evaluation/parser.py) on tree-sitter-bash (TEMPA-123b, from the TEMPA-122
// spike; the server parses with tree-sitter-bash too since TEMPA-312). It must give the same ParsedCommand tree,
// field for field: the parity corpora (api/tests/policy_parity/corpus.json and command_corpus.json) hold the two to
// each other in CI. A command this parser cannot read gets no policy decision, as on the server. These
// tree-sitter-bash bugs are worked around here, as there: here-documents (cut out before parsing), redirect binding
// (`a && b > f` redirects b, and in `a && b 2>/dev/null | c` only b is piped), `$'…'` (an unknown value) and
// `[ -f ~/x ]` (~/x is one word). Like the server it keeps a few constructs unread, so no decision loosens:
// `&&`, `||` and `&` inside `$(…)` and `<(…)`, `;;` outside `case`, and `select`.
import type { Node, Parser } from "web-tree-sitter";

export class ParseError extends Error {}

export interface ParsedCommand {
  executable: string;
  subcommand: string | null;
  arguments: string[];
  flags: string[];
  options: Record<string, string>;
  repeated_options: Record<string, string[]>;
  redirects: [string, string][];
  pipes: ParsedCommand[];
  chained: ParsedCommand[];
  process_substitutions: ParsedCommand[];
  expanded_words: string[];
  test_paths: string[];
  group: ParsedCommand[] | null;
  operator: string | null;
  location_unknown_before: boolean;
  location_unknown_after: boolean;
  sensitive_assignment: boolean;
}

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
  (
    "BASH_ENV ENV IFS HOME SHELLOPTS BASHOPTS PROMPT_COMMAND NODE_OPTIONS PYTHONSTARTUP PYTHONHOME PERL5OPT " +
    "RUBYOPT JAVA_TOOL_OPTIONS PAGER EDITOR VISUAL SSH_ASKPASS SUDO_ASKPASS MANPAGER LESSOPEN LESSCLOSE BROWSER " +
    "PS1 PS4 ZDOTDIR PERL5LIB RUBYLIB"
  ).split(" "),
);
const SENSITIVE_VAR_PREFIXES = ["LD_", "DYLD_", "GIT_"];
const SUBCOMMAND_EXECUTABLES = new Set(
  "git docker podman kubectl terraform terragrunt gh az gcloud aws npm pip uv cargo ruff mypy black pytest vale".split(
    " ",
  ),
);
const TEST_UNARY_FILE_OPS = new Set("-a -e -f -d -r -w -x -s -L -h -p -S -b -c -g -u -k -O -G -N".split(" "));
const TEST_BINARY_FILE_OPS = new Set(["-nt", "-ot", "-ef"]);
const TEST_EXPRESSION_STARTS = new Set(["!", "(", "-a", "-o"]);

/** Argument nodes: everything tree-sitter-bash puts where bashlex has a word. */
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
/** Kept verbatim in a word's value, as bashlex does: the shell expands them later. */
const VERBATIM = new Set(["command_substitution", "process_substitution", "expansion", "simple_expansion"]);
const REDIRECT_TYPES = new Set(["file_redirect", "heredoc_redirect", "herestring_redirect"]);
const SEPARATORS = new Set([";", "&", "\n", "&&", "||", ";;"]);
const COMMAND_TYPES = new Set(["command", "declaration_command", "unset_command", "test_command"]);
const COMPOUND_TYPES = new Set([
  "subshell",
  "compound_statement",
  "for_statement",
  "while_statement",
  "if_statement",
]);
const HEREDOC = /(?<!<)<<(?!<)(-?)[ \t]*(\\?[A-Za-z0-9_.-]+)/g;
const HEREDOC_PLACEHOLDER = /^__HEREDOC_(\d+)__$/;

export function isSensitiveVariable(name: string): boolean {
  return (
    name.includes("PATH") ||
    SENSITIVE_VAR_PREFIXES.some((p) => name.startsWith(p)) ||
    SENSITIVE_VARS.has(name)
  );
}

/** For `test` and `[`: the operands of file tests, in order. */
export function fileTestOperands(all: string[]): string[] {
  const words = all.length && all[all.length - 1] === "]" ? all.slice(0, -1) : all;
  const paths: string[] = [];
  words.forEach((word, i) => {
    const next = words[i + 1];
    const startsExpression = i === 0 || TEST_EXPRESSION_STARTS.has(words[i - 1] as string);
    if (TEST_UNARY_FILE_OPS.has(word) && next !== undefined) {
      if (word !== "-a" || startsExpression) paths.push(next);
    } else if (TEST_BINARY_FILE_OPS.has(word) && next !== undefined && i > 0) {
      paths.push(words[i - 1] as string, next);
    }
  });
  return paths;
}

function parsedCommand(fields: Partial<ParsedCommand>): ParsedCommand {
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

const group = (statements: ParsedCommand[]): ParsedCommand => parsedCommand({ group: statements });

/** Known variable values (null: set to something unknown) and how much of the statement budget is left. */
class Scope {
  constructor(
    readonly original: string,
    readonly env: Map<string, string | null>,
    readonly budget: { left: number },
    readonly conditional = false,
    readonly inCompound = false,
  ) {}

  subshell(): Scope {
    return new Scope(this.original, new Map(this.env), this.budget);
  }

  withConditional(conditional: boolean, inCompound = this.inCompound): Scope {
    return new Scope(this.original, this.env, this.budget, conditional, inCompound);
  }

  assign(word: string, value: string | null): void {
    const name = word.split("=", 1)[0] as string;
    const match = NAME_PREFIX.exec(name);
    if (!match) return;
    this.env.set(match[0], match[0] !== name || this.conditional ? null : value);
  }

  forgetAll(): void {
    this.env.clear();
    for (const name of SHELL_BEHAVIOUR_VARS) this.env.set(name, null);
  }

  spend(): void {
    this.budget.left -= 1;
    if (this.budget.left < 0) throw new ParseError("Command too large for policy validation");
  }
}

// --- tree helpers ------------------------------------------------------------------------------------------

function kids(n: Node): Node[] {
  const out: Node[] = [];
  for (let i = 0; i < n.childCount; i++) {
    const c = n.child(i);
    if (c) out.push(c);
  }
  return out;
}

function* walk(node: Node): Generator<Node> {
  yield node;
  for (const c of kids(node)) yield* walk(c);
}

const slice = (original: string, n: Node): string => original.slice(n.startIndex, n.endIndex);

/** The value bashlex gives a word: quotes and backslashes removed, expansions kept as written. */
function wordValue(node: Node, original: string): string {
  if (VERBATIM.has(node.type)) return slice(original, node);
  const verbatim: [number, number][] = [];
  for (const n of walk(node)) {
    const inside = verbatim.some(([s, e]) => n.startIndex >= s && n.endIndex <= e);
    if (n !== node && VERBATIM.has(n.type) && !inside) verbatim.push([n.startIndex, n.endIndex]);
  }
  let out = "";
  let i = node.startIndex;
  const end = node.endIndex;
  let inDouble = false;
  while (i < end) {
    const range = verbatim.find(([s]) => s === i);
    if (range) {
      out += original.slice(range[0], range[1]);
      i = range[1];
      continue;
    }
    const c = original[i] as string;
    const next = original[i + 1];
    if (inDouble) {
      if (c === '"') inDouble = false;
      else if (c === "\\" && i + 1 < end && next !== undefined && '"\\$`\n'.includes(next)) {
        if (next !== "\n") out += next;
        i++;
      } else out += c;
    } else if (c === "'") {
      const close = closing(original, i + 1, end);
      out += original.slice(i + 1, close);
      i = close;
    } else if (c === "$" && next === "'") {
      // bashlex reads $'...' as a parameter: $ plus the text without backslashes, never decoded
      const close = closing(original, i + 2, end);
      out += `$${original.slice(i + 2, close).replace(/\\(.)/gs, "$1")}`;
      i = close;
    } else if (c === '"') inDouble = true;
    else if (c === "\\" && i + 1 < end) {
      if (next !== "\n") out += next;
      i++;
    } else out += c;
    i++;
  }
  return out;
}

/** The closing single quote from `from` on, or the word's end when there is none. */
function closing(original: string, from: number, end: number): number {
  const close = original.indexOf("'", from);
  return close < 0 ? end : close;
}

/** The first word and the plain words of a command-like node (Python's _assigned_names and _contains_cd). */
function commandWords(node: Node, original: string): string[] {
  if (node.type === "command") {
    const all = kids(node);
    return all
      .filter(
        (c, i) =>
          c.type === "command_name" || (WORD_TYPES.has(c.type) && node.fieldNameForChild(i) === "argument"),
      )
      .map((c) => wordValue(c.type === "command_name" ? (c.child(0) as Node) : c, original));
  }
  if (node.type === "declaration_command" || node.type === "unset_command") {
    return kids(node).map((c) => (c.isNamed ? wordValue(c, original) : c.type));
  }
  return [];
}

/** Every variable the nodes may set; null when they may replace the environment (source, eval). */
function assignedNames(nodes: Node[], original: string): Set<string> | null {
  const names = new Set<string>();
  for (const root of nodes) {
    for (const n of walk(root)) {
      if (n.type === "variable_assignment") names.add(slice(original, n).split("=", 1)[0] as string);
      else if (n.type === "for_statement") names.add(n.childForFieldName("variable")?.text ?? "");
      else if (n.type === "command" || n.type === "declaration_command" || n.type === "unset_command") {
        const words = commandWords(n, original);
        const first = words[0];
        if (first === undefined) continue;
        if (ENV_REPLACING.has(first)) return null;
        if (DECLARING.has(first) || ASSIGNING.has(first))
          for (const w of words.slice(1)) names.add(w.split("=", 1)[0] as string);
      }
    }
  }
  const out = new Set<string>();
  for (const name of names) {
    const m = NAME_PREFIX.exec(name);
    if (m) out.add(m[0]);
  }
  return out;
}

/** `echo <literal words>` prints what is known, so $(echo x) is x. */
function knownOutput(command: ParsedCommand): string | null {
  const plain =
    command.executable === "echo" &&
    !command.flags.length &&
    !Object.keys(command.options).length &&
    !command.redirects.length &&
    !command.expanded_words.length &&
    !command.chained.length &&
    !command.pipes.length &&
    !command.process_substitutions.length;
  return plain ? command.arguments.join(" ") : null;
}

function containsCd(node: Node, original: string): boolean {
  for (const n of walk(node)) if (n.type === "command" && commandWords(n, original)[0] === "cd") return true;
  return false;
}

const movesCwd = (node: Node, statements: ParsedCommand[], original: string): boolean =>
  containsCd(node, original) || statements.some((s) => s.executable === "cd" && !s.pipes.length);

function isLikelySubcommand(executable: string, word: string): boolean {
  return SUBCOMMAND_EXECUTABLES.has(executable) && !word.includes("/") && !word.includes(".");
}

interface Heredoc {
  op: string;
  delimiter: string;
  dash: boolean;
}

type Part =
  | { kind: "literal"; value: string }
  | { kind: "word"; node: Node }
  | { kind: "assignment"; node: Node }
  | { kind: "redirect"; node: Node };

interface Word {
  value: string | null;
  expanded: boolean;
  subs: ParsedCommand[];
}

/**
 * The pipeline part of `a && b 2>/dev/null | c`. tree-sitter-bash reads it as `(a && b 2>/dev/null) | c`; the shell
 * runs `a && (b 2>/dev/null | c)`. The list before b stays in the enclosing sequence (`before`), and b with its
 * redirects starts the pipeline.
 */
class SplitPipeline {
  readonly type = "split_pipeline";
  readonly isNamed = true;

  constructor(
    readonly before: Node[],
    readonly elements: Node[],
    readonly target: Node,
    readonly redirects: Node[],
  ) {}
}

const named = (n: Node): Node[] => kids(n).filter((c) => c.isNamed && c.type !== "comment");

/** The pipeline split where tree-sitter-bash pipes a whole list; null when it reads the pipeline as the shell does. */
function splitPipeline(node: Node): SplitPipeline | null {
  if (node.type !== "pipeline") return null;
  const elements = named(node);
  const first = elements[0];
  if (!first || first.type !== "redirected_statement") return null;
  const body = first.childForFieldName("body");
  if (!body || body.type !== "list") return null;
  // A list is (left, operator, right), nested to the left
  const parts = kids(body);
  const right = parts[parts.length - 1] as Node;
  const piped = right.type === "pipeline" ? named(right) : [right];
  return new SplitPipeline(
    parts.slice(0, -1),
    [...piped, ...elements.slice(1)],
    rightmost(right),
    kids(first).filter((c) => REDIRECT_TYPES.has(c.type)),
  );
}

/** The operators that join the statements of a body (lists flattened). */
function listOperators(nodes: Node[]): Set<string> {
  const operators = new Set<string>();
  for (const n of nodes) {
    const split = splitPipeline(n);
    const body = n.type === "redirected_statement" ? n.childForFieldName("body") : null;
    let inner: Node[] | null = null;
    if (n.type === "list") inner = kids(n);
    else if (split) inner = split.before;
    // a && b > f, read by tree-sitter-bash as (a && b) > f
    else if (body && body.type === "list") inner = [body];
    else if (!n.isNamed) operators.add(n.type);
    if (inner) for (const op of listOperators(inner)) operators.add(op);
  }
  return operators;
}

/** In `[ -f ~/x ]` tree-sitter-bash reads ~ as a unary operator on /x; the shell sees one word, ~/x. */
const isTildeWord = (n: Node): boolean => n.type === "unary_expression" && n.child(0)?.type === "~";

/**
 * tree-sitter-bash mis-parses here-documents followed by more redirects, a pipe or && on the same line (the rest
 * of the line, or the body, ends up inside the heredoc_redirect). Cut the bodies out first, as the shell reads
 * them, and leave a placeholder redirect: `cat << EOF > x` becomes `cat < __HEREDOC_0__ > x`.
 */
function cutHeredocs(command: string, heredocs: Heredoc[]): string {
  const lines = command.split("\n");
  const out: string[] = [];
  for (let i = 0; i < lines.length; i++) {
    const pending: Heredoc[] = [];
    const line = (lines[i] as string).replace(
      HEREDOC,
      (match: string, dash: string, delimiter: string, offset: number, whole: string) => {
        const before = whole.slice(0, offset);
        if ((before.split("'").length - 1) % 2 || (before.split('"').length - 1) % 2) return match; // quoted
        const doc = { op: `<<${dash}`, delimiter: delimiter.replace(/^\\/, ""), dash: !!dash };
        pending.push(doc);
        heredocs.push(doc);
        return `< __HEREDOC_${heredocs.length - 1}__`;
      },
    );
    out.push(line);
    for (const doc of pending) {
      const body: string[] = [];
      for (i++; i < lines.length; i++) {
        const raw = lines[i] as string;
        const candidate = doc.dash ? raw.replace(/^\t+/, "") : raw;
        if (candidate === doc.delimiter) break;
        body.push(raw);
      }
      if (i >= lines.length) {
        throw new ParseError(
          "Command too complex for policy validation: here-document delimited by end-of-file",
        );
      }
      if (UNESCAPED_SUBSTITUTION.test(body.join("\n"))) {
        throw new ParseError("Command substitution in here-document not supported");
      }
    }
  }
  return out.join("\n");
}

/** One parse: the here-documents cut out of the command and redirects moved to the command they belong to. */
class Parse {
  readonly heredocs: Heredoc[] = [];
  readonly extraRedirects = new Map<number, Node[]>();

  sequenceNode(statements: ParsedCommand[]): ParsedCommand {
    const [first, ...rest] = statements;
    if (!first) return parsedCommand({ group: [] });
    first.chained = rest;
    return first;
  }

  /**
   * Statements and separators in order (a program, a body, a flattened `list`): Python's _list_statements. At
   * the top level a newline separates two bashlex nodes, so it sets no operator.
   */
  sequence(nodes: Node[], scope: Scope, topLevel = false): ParsedCommand[] {
    const flat: (Node | SplitPipeline)[] = [];
    const flatten = (n: Node): void => {
      const split = splitPipeline(n);
      if (n.type === "list") kids(n).forEach(flatten);
      else if (split) {
        split.before.forEach(flatten);
        flat.push(split);
      } else flat.push(n);
    };
    nodes.forEach(flatten);
    const statements: ParsedCommand[] = [];
    let conditional = false;
    flat.forEach((part, i) => {
      // Only case uses ;; (and case is not supported): bash refuses it
      if (part.type === ";;") throw new ParseError("Command too complex for policy validation: ;;");
      if (!part.isNamed) {
        if (SEPARATORS.has(part.type)) conditional = part.type === "&&" || part.type === "||";
        return;
      }
      if (part.type === "comment") return;
      const next = flat[i + 1];
      let op = next && !next.isNamed && SEPARATORS.has(next.type) ? next.type : null;
      if (op === "\n" && topLevel) op = null;
      const partStatements =
        op === "&"
          ? [group(this.statementsOf(part, scope.subshell()))]
          : this.statementsOf(part, scope.withConditional(scope.conditional || conditional));
      const last = partStatements[partStatements.length - 1];
      if (last && last.operator === null) last.operator = op;
      statements.push(...partStatements);
    });
    return statements;
  }

  statementsOf(node: Node | SplitPipeline, scope: Scope): ParsedCommand[] {
    if (node instanceof SplitPipeline) {
      // The redirects belong to the last command before the first pipe
      const target = node.target;
      this.extraRedirects.set(target.id, [...node.redirects, ...(this.extraRedirects.get(target.id) ?? [])]);
      return [this.pipe(node.elements, scope)];
    }
    if (splitPipeline(node)) return this.sequence([node], scope);
    switch (node.type) {
      case "list":
        return this.sequence([node], scope);
      case "pipeline":
        return [this.pipe(named(node), scope)];
      case "negated_command": {
        const statements = kids(node)
          .filter((c) => c.isNamed)
          .flatMap((c) => this.statementsOf(c, scope));
        return statements.length === 1 ? statements : [group(statements)];
      }
      case "redirected_statement":
        return this.redirected(node, scope);
      case "variable_assignment":
      case "variable_assignments":
        return [this.command(node, scope, [])];
      case "subshell":
        return [group(this.sequence(kids(node).slice(1, -1), scope.subshell()))];
      case "compound_statement":
        return this.sequence(kids(node).slice(1, -1), scope);
      case "for_statement":
        // tree-sitter-bash reads select as a for loop; it runs its body with whatever the user picks, any number
        // of times
        if (node.child(0)?.type === "select") throw new ParseError("Compound command not supported: select");
        return this.forStatements(node, scope);
      case "while_statement":
      case "if_statement":
        return this.conditionalStatements(node, scope);
      case "function_definition":
        throw new ParseError("Unsupported node in list: function");
      case "case_statement":
      case "c_style_for_statement":
        throw new ParseError(`Compound command not supported: ${node.type}`);
      default:
        if (COMMAND_TYPES.has(node.type)) return [this.command(node, scope, [])];
        throw new ParseError(`Unsupported node kind: ${node.type}`);
    }
  }

  redirected(node: Node, scope: Scope): ParsedCommand[] {
    const body = node.childForFieldName("body");
    const redirects = kids(node).filter((c) => REDIRECT_TYPES.has(c.type));
    if (body && COMPOUND_TYPES.has(body.type))
      throw new ParseError("Redirects on compound commands not supported");
    if (body && (body.type === "list" || body.type === "pipeline" || body.type === "negated_command")) {
      // tree-sitter-bash reads `a && b > f` as `(a && b) > f`; the shell gives the redirect to b
      const last = rightmost(body);
      this.extraRedirects.set(last.id, [...redirects, ...(this.extraRedirects.get(last.id) ?? [])]);
      return this.statementsOf(body, scope);
    }
    return [this.command(body, scope, [...redirects, ...(this.extraRedirects.get(node.id) ?? [])])];
  }

  pipe(elements: Node[], scope: Scope): ParsedCommand {
    // Every element of a pipeline runs in its own subshell; one of several statements as a group, so a later
    // .chained cannot overwrite the rest of { a; b; } | c
    const commands = elements.map((element) => {
      const statements = this.statementsOf(element, scope.subshell());
      return statements.length === 1 ? (statements[0] as ParsedCommand) : group(statements);
    });
    const [first, ...rest] = commands;
    if (!first) throw new ParseError("Empty pipeline");
    first.pipes = rest;
    return first;
  }

  enterConditional(node: Node, scope: Scope): Scope {
    const names = assignedNames([node], scope.original);
    if (names === null) scope.forgetAll();
    else for (const name of names) scope.env.set(name, null);
    return scope.withConditional(true, true);
  }

  /** while/until/if: every condition and branch, flattened in order. */
  conditionalStatements(node: Node, scope: Scope): ParsedCommand[] {
    const inner = this.enterConditional(node, scope);
    const parts: Node[] = [];
    const collect = (n: Node): void => {
      for (const c of kids(n)) {
        if (c.type === "do_group" || c.type === "elif_clause" || c.type === "else_clause") collect(c);
        else if (c.isNamed || SEPARATORS.has(c.type)) parts.push(c);
      }
    };
    collect(node);
    const statements = this.sequence(parts, inner);
    const first = statements[0];
    if (node.type !== "if_statement" && first && movesCwd(node, statements, scope.original)) {
      first.location_unknown_before = true;
    }
    return statements;
  }

  forStatements(node: Node, scope: Scope): ParsedCommand[] {
    const variable = node.childForFieldName("variable")?.text ?? "";
    const all = kids(node);
    const hasIn = all.some((c) => c.type === "in");
    const words = hasIn ? all.filter((_, i) => node.fieldNameForChild(i) === "value") : [];
    const bodyNode = node.childForFieldName("body");
    const body = bodyNode ? kids(bodyNode).filter((c) => c.type !== "do" && c.type !== "done") : [];

    const statements: ParsedCommand[] = [];
    const items: string[] = [];
    let literal = hasIn;
    const substitutions: ParsedCommand[] = [];
    for (const w of words) {
      const { value, expanded, subs } = this.word(w, scope);
      substitutions.push(...subs);
      const raw = slice(scope.original, w);
      if (expanded || [..."*?[{~"].some((c) => raw.includes(c))) literal = false;
      if (value !== null) items.push(value);
    }
    if (substitutions.length) {
      scope.spend();
      statements.push(parsedCommand({ group: [], process_substitutions: substitutions }));
    }
    const bodyNames = assignedNames(body, scope.original);
    const reassigned = bodyNames === null || bodyNames.has(variable);
    const inner = this.enterConditional(node, scope);
    if (literal && !reassigned && items.length > 0 && items.length <= MAX_FOR_ITEMS) {
      for (const item of items) {
        inner.env.set(variable, item);
        statements.push(...this.sequence(body, inner));
      }
    } else {
      inner.env.set(variable, null);
      const bodyStatements = this.sequence(body, inner);
      const first = bodyStatements[0];
      if (first && movesCwd(node, bodyStatements, scope.original)) first.location_unknown_before = true;
      statements.push(...bodyStatements);
    }
    inner.env.set(variable, null);
    return statements;
  }

  /** Python's _word: the value after expansion, whether it is unknown, and the substitutions it runs. */
  word(node: Node, scope: Scope): Word {
    const original = scope.original;
    const value = wordValue(node, original);
    const subs: ParsedCommand[] = [];
    const spans: [number, number, string | null][] = [];
    const visit = (n: Node): void => {
      if (n.type === "command_substitution") {
        const sub = this.substitution(n, scope);
        subs.push(sub);
        spans.push([n.startIndex, n.endIndex, knownOutput(sub)]);
        return;
      }
      if (n.type === "process_substitution") {
        subs.push(this.substitution(n, scope));
        return;
      }
      if (n.type === "arithmetic_expansion")
        throw new ParseError("Command too complex for policy validation: arithmetic expansion");
      if (n.type === "simple_expansion" || n.type === "expansion") {
        const name =
          n.type === "simple_expansion"
            ? original.slice(n.startIndex + 1, n.endIndex)
            : original.slice(n.startIndex + 2, n.endIndex - 1);
        const known = NAME.test(name) && scope.env.has(name) ? (scope.env.get(name) ?? null) : null;
        spans.push([n.startIndex, n.endIndex, known]);
        return;
      }
      if (n.type === "ansi_c_string") {
        // never decoded (cat $'\x2fetc/passwd'): an unknown value, as for bashlex
        spans.push([n.startIndex, n.endIndex, null]);
        return;
      }
      if (n.type === "raw_string") {
        // bashlex quirk, copied: '$R'/x still counts as an expansion of $R ('$R' on its own does not)
        const whole = n.startIndex === node.startIndex && n.endIndex === node.endIndex;
        if (!whole && /\$[A-Za-z_{]/.test(n.text)) spans.push([n.startIndex, n.endIndex, null]);
        return;
      }
      kids(n).forEach(visit);
    };
    visit(node);
    // ~ at the start of an unquoted word is $HOME, which the command itself changed
    if (scope.env.has("HOME") && original[node.startIndex] === "~")
      spans.unshift([node.startIndex, node.startIndex + 1, null]);

    if (!spans.length) return { value, expanded: false, subs };
    spans.sort((a, b) => a[0] - b[0]);
    const substituted = substitute(node, spans, scope);
    if (substituted === null) return { value, expanded: true, subs };
    if (substituted === "" && !slice(original, node).includes('"'))
      return { value: null, expanded: false, subs };
    return { value: substituted, expanded: false, subs };
  }

  /** A $(...), `...` or <(...) body: runs in a subshell. */
  substitution(node: Node, scope: Scope): ParsedCommand {
    const body = kids(node).slice(1, -1);
    const operators = listOperators(body);
    if (node.child(0)?.type !== "`" && (operators.has("&&") || operators.has("||") || operators.has("&"))) {
      // bashlex refused &&, || and & in $(...) and <(...) (not in backticks), so the command got no decision;
      // the server keeps that, so that no decision becomes more permissive
      throw new ParseError("Command too complex for policy validation: &&, || or & in $(...) or <(...)");
    }
    return this.sequenceNode(this.sequence(body, scope.subshell()));
  }

  command(node: Node | null, scope: Scope, given: Node[]): ParsedCommand {
    scope.spend();
    const redirectNodes = node && given.length === 0 ? (this.extraRedirects.get(node.id) ?? []) : given;
    const items: Part[] = node ? commandParts(node) : [];
    for (const r of redirectNodes) items.push({ kind: "redirect", node: r });

    const words: string[] = [];
    const redirects: [string, string][] = [];
    const subs: ParsedCommand[] = [];
    const expanded: string[] = [];
    const assignments: [string | null, boolean][] = [];
    for (const part of items) {
      if (part.kind === "literal") words.push(part.value);
      else if (part.kind === "word") {
        const w = this.word(part.node, scope);
        subs.push(...w.subs);
        if (w.value === null) continue;
        if (w.expanded) expanded.push(w.value);
        words.push(w.value);
      } else if (part.kind === "assignment") {
        // Prefix assignments (X=1 cmd) run their substitutions too; an array's value (X=(a b)) is unknown
        const w = this.word(part.node, scope);
        subs.push(...w.subs);
        const array = kids(part.node).some((c) => c.type === "array");
        assignments.push([w.value, w.expanded || array]);
      } else {
        const redirect = this.redirect(part.node, scope, subs, expanded);
        if (redirect) redirects.push(redirect);
      }
    }

    if (!words.length) return this.assignmentOnly(assignments, redirects, subs, scope);
    return this.simpleCommand(words, assignments, redirects, subs, expanded, scope);
  }

  redirect(r: Node, scope: Scope, subs: ParsedCommand[], expanded: string[]): [string, string] | undefined {
    const op = kids(r).find((c) => !c.isNamed)?.type ?? ">";
    if (r.type === "heredoc_redirect") {
      const body = kids(r).find((c) => c.type === "heredoc_body");
      if (body && UNESCAPED_SUBSTITUTION.test(body.text)) {
        throw new ParseError("Command substitution in here-document not supported");
      }
      const start = kids(r).find((c) => c.type === "heredoc_start");
      return [op, start ? start.text : ""];
    }
    const destination = r.childForFieldName("destination") ?? kids(r).find((c) => WORD_TYPES.has(c.type));
    if (!destination) return undefined;
    if ((op === ">&" || op === "<&") && /^(\d+|-)$/.test(destination.text)) return undefined; // a file descriptor
    const heredoc = op === "<" ? HEREDOC_PLACEHOLDER.exec(destination.text) : null;
    if (heredoc) {
      const doc = this.heredocs[Number(heredoc[1])] as Heredoc;
      return [doc.op, doc.delimiter];
    }
    const w = this.word(destination, scope);
    subs.push(...w.subs);
    const target = w.value ?? destination.text;
    if (w.value === null || w.expanded) expanded.push(target);
    return [op, target];
  }

  assignmentOnly(
    assignments: [string | null, boolean][],
    redirects: [string, string][],
    subs: ParsedCommand[],
    scope: Scope,
  ): ParsedCommand {
    for (const [value, expanded] of assignments) {
      if (value === null) continue;
      scope.assign(value, expanded ? null : value.split("=").slice(1).join("="));
    }
    const sensitive = assignments.some(
      ([value]) => !!value && isSensitiveVariable(value.split("=", 1)[0] as string),
    );
    return parsedCommand({
      group: redirects.length || sensitive ? null : [],
      sensitive_assignment: sensitive,
      redirects,
      process_substitutions: subs,
    });
  }

  simpleCommand(
    words: string[],
    assignments: [string | null, boolean][],
    redirects: [string, string][],
    subs: ParsedCommand[],
    expanded: string[],
    scope: Scope,
  ): ParsedCommand {
    const [executable, ...remaining] = words as [string, ...string[]];
    trackAssignments(executable, remaining, expanded, scope);

    let subcommand: string | null = null;
    const args: string[] = [];
    const flags: string[] = [];
    const options: Record<string, string> = {};
    const repeated: Record<string, string[]> = {};
    const setOption = (key: string, value: string): void => {
      if (Object.hasOwn(options, key)) (repeated[key] ??= []).push(options[key] as string);
      options[key] = value;
    };
    for (let i = 0; i < remaining.length; i++) {
      const part = remaining[i] as string;
      const next = remaining[i + 1];
      if (part.startsWith("-")) {
        if (part.includes("=")) {
          const eq = part.indexOf("=");
          const value = part.slice(eq + 1);
          setOption(part.slice(0, eq), value);
          if (expanded.includes(part)) expanded.push(value);
        } else if (next !== undefined && !next.startsWith("-")) {
          setOption(part, next);
          i++;
        } else flags.push(part);
      } else if (!subcommand && !args.length && isLikelySubcommand(executable, part)) subcommand = part;
      else args.push(part);
    }

    const prefixNames = new Set(
      assignments.filter(([v]) => !!v).map(([v]) => (v as string).split("=", 1)[0] as string),
    );
    return parsedCommand({
      executable,
      subcommand,
      arguments: args,
      flags,
      options,
      repeated_options: repeated,
      redirects,
      process_substitutions: subs,
      expanded_words: expanded,
      test_paths: testPaths(executable, remaining),
      location_unknown_after:
        executable === "cd" &&
        (scope.inCompound ||
          scope.env.has("HOME") ||
          scope.env.has("CDPATH") ||
          prefixNames.has("HOME") ||
          prefixNames.has("CDPATH")),
      sensitive_assignment: [...prefixNames].some(isSensitiveVariable),
    });
  }
}

/** The paths a test, [ or [[ checks ([[ ]]'s file tests are checked like those of [ ]). */
function testPaths(executable: string, words: string[]): string[] {
  if (executable === "[[")
    return fileTestOperands(words[words.length - 1] === "]]" ? words.slice(0, -1) : words);
  if (executable === "test" || executable === "[") return fileTestOperands(words);
  return [];
}

function rightmost(node: Node): Node {
  if (node.type === "list" || node.type === "pipeline" || node.type === "negated_command") {
    const named = kids(node).filter((c) => c.isNamed && c.type !== "comment");
    const last = named[named.length - 1];
    if (!last) throw new ParseError("Empty statement");
    return rightmost(last);
  }
  if (COMPOUND_TYPES.has(node.type)) throw new ParseError("Redirects on compound commands not supported");
  return node;
}

function substitute(node: Node, spans: [number, number, string | null][], scope: Scope): string | null {
  const raw = slice(scope.original, node);
  if (raw.includes("'") || raw.includes("\\") || scope.env.has("IFS")) return null;
  let result = "";
  let cursor = node.startIndex;
  for (const [start, end, value] of spans) {
    if (value === null || [...value].some((c) => UNSAFE_VALUE_CHARS.has(c))) return null;
    result += scope.original.slice(cursor, start) + value;
    cursor = end;
  }
  result += scope.original.slice(cursor, node.endIndex);
  return result.replaceAll('"', "");
}

/** The parts of a command-like node in order: words, prefix assignments and redirects. */
function commandParts(node: Node): Part[] {
  if (node.type === "variable_assignment") return [{ kind: "assignment", node }];
  const all = kids(node);
  if (node.type === "variable_assignments")
    return all.filter((c) => c.isNamed).map((c) => ({ kind: "assignment", node: c }));
  if (node.type === "test_command") {
    const leaves: Part[] = [];
    const collect = (n: Node): void => {
      if (WORD_TYPES.has(n.type) || isTildeWord(n)) leaves.push({ kind: "word", node: n });
      else if (n.childCount === 0 || n.type === "test_operator")
        leaves.push({ kind: "literal", value: n.text });
      else kids(n).forEach(collect);
    };
    collect(node);
    return leaves;
  }
  const declaring = node.type === "declaration_command" || node.type === "unset_command";
  const parts: Part[] = [];
  all.forEach((c, i) => {
    const field = node.fieldNameForChild(i);
    if (c.type === "variable_assignment" && node.type === "command")
      parts.push({ kind: "assignment", node: c });
    else if (c.type === "command_name") parts.push({ kind: "word", node: c.child(0) as Node });
    else if (REDIRECT_TYPES.has(c.type)) parts.push({ kind: "redirect", node: c });
    else if (!c.isNamed && declaring) parts.push({ kind: "literal", value: c.type });
    else if (c.type === "variable_assignment" || c.type === "variable_name")
      parts.push({ kind: "word", node: c });
    else if (WORD_TYPES.has(c.type) && (field === "argument" || node.type !== "command"))
      parts.push({ kind: "word", node: c });
    else if (c.type !== "comment" && c.isNamed) throw new ParseError(`Unsupported part: ${c.type}`);
  });
  return parts;
}

function trackAssignments(executable: string, words: string[], expanded: string[], scope: Scope): void {
  if (ENV_REPLACING.has(executable)) scope.forgetAll();
  else if (DECLARING.has(executable)) {
    const withFlags = words.some((w) => w.startsWith("-"));
    for (const w of words) {
      if (!w.includes("=")) continue;
      const known = !withFlags && !expanded.includes(w);
      scope.assign(w, known ? w.split("=").slice(1).join("=") : null);
    }
  } else if (ASSIGNING.has(executable)) for (const w of words) scope.assign(w, null);
}

/** Parse one command line with a ready tree-sitter parser (see `grammar.ts`). Throws ParseError. */
export function parseCommand(parser: Parser, command: string): ParsedCommand {
  if (!command || !command.trim()) throw new ParseError("Empty command");
  const parse = new Parse();
  const text = cutHeredocs(command, parse.heredocs);
  const tree = parser.parse(text);
  if (!tree) throw new ParseError("Command too complex for policy validation: no tree");
  try {
    const root = tree.rootNode;
    if (root.hasError) throw new ParseError("Command too complex for policy validation: syntax error");
    const scope = new Scope(text, new Map(), { left: MAX_STATEMENTS });
    return parse.sequenceNode(parse.sequence(kids(root), scope, true));
  } finally {
    tree.delete();
  }
}

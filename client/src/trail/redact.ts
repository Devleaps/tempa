// Secret redaction for the decision trail (#678): what the CLI removes from a transcript before it leaves the
// laptop. tempa-api scans every segment again with the same rules (api/tempa_api/redaction.py), so keep both in
// step. Pure.
//
// gitleaks-style token formats, plus `.env`-style assignments to a name that says it holds a secret. A
// transcript line is JSON: every string in it is scanned on its own, a string under a key that names a secret is
// replaced whole, and the contents of a secrets file a tool read, printed or wrote are replaced whole. Each
// replacement is `[REDACTED:<kind>]`, counted; the value is never kept.

import { patchPaths } from "../patch.js";

const REDACTED = /^\[REDACTED:[a-z_]+\]$/;

const PLACEHOLDER = new RegExp(
  "^(?:<.*>|\\$\\{?.*|\\{\\{.*|%\\(?.*|x{3,}|\\*{3,}|\\.{3,}|changeme|password|secret|example|redacted|" +
    "your[_-].*|none|null|true|false|undefined|\\[REDACTED:.*|" +
    "(?:os\\.|process\\.|env\\.|settings\\.|config\\.|self\\.|getenv|secrets\\.).*)$",
  "i",
);

const SECRET_NAME_SOURCE =
  "(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|client[_-]?secret|" +
  "credentials?|auth[_-]?key|session[_-]?key|signing[_-]?key|encryption[_-]?key|passphrase)";
const SECRET_NAME = new RegExp(SECRET_NAME_SOURCE, "i");

interface Rule {
  kind: string;
  pattern: RegExp;
  /** The group replaced by the marker; 0 is the whole match. Groups before it are kept. */
  group?: number;
}

const RULES: Rule[] = [
  {
    kind: "private_key",
    pattern:
      /-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|$)/g,
  },
  { kind: "aws_access_key", pattern: /\b(?:AKIA|ASIA|AGPA|AIDA|AROA)[0-9A-Z]{16}\b/g },
  {
    kind: "aws_secret_key",
    pattern: /(aws_secret_access_key\s*[=:]\s*["']?)([A-Za-z0-9/+]{40})/gi,
    group: 2,
  },
  { kind: "github_token", pattern: /\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b/g },
  { kind: "gitlab_token", pattern: /\bglpat-[A-Za-z0-9_-]{20,}\b/g },
  { kind: "anthropic_key", pattern: /\bsk-ant-[A-Za-z0-9_-]{20,}/g },
  { kind: "openai_key", pattern: /\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{32,}/g },
  { kind: "slack_token", pattern: /\bxox[abposre]-[A-Za-z0-9-]{10,}/g },
  { kind: "slack_webhook", pattern: /https:\/\/hooks\.slack\.com\/(?:services|workflows)\/[A-Za-z0-9/_-]+/g },
  { kind: "google_api_key", pattern: /\bAIza[0-9A-Za-z_-]{35}\b/g },
  { kind: "stripe_key", pattern: /\b(?:(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,}|whsec_[0-9A-Za-z]{16,})\b/g },
  { kind: "npm_token", pattern: /\bnpm_[A-Za-z0-9]{36}\b/g },
  { kind: "pypi_token", pattern: /\bpypi-[A-Za-z0-9_-]{50,}/g },
  { kind: "jwt", pattern: /\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}/g },
  {
    kind: "authorization",
    pattern: /(\bauthorization\s*[:=]\s*["']?(?:bearer|basic|token)\s+)([A-Za-z0-9._~+/=-]{8,})/gi,
    group: 2,
  },
  { kind: "bearer_token", pattern: /(\bbearer\s+)([A-Za-z0-9._~+/=-]{20,})/gi, group: 2 },
  {
    kind: "url_credentials",
    pattern: /([a-z0-9+.-]:\/\/[^\s:/@"']+:)(?!\[REDACTED:)([^\s@/"']{3,})(@)/gi,
    group: 2,
  },
];

const ASSIGNMENT = new RegExp(
  `(${SECRET_NAME_SOURCE}[A-Za-z0-9_.-]{0,200})(\\\\?["']?\\s*[:=]\\s*\\\\?["']?)([^\\s"'\`,;\\\\]{6,})`,
  "gi",
);

const SECRET_FILES =
  /(?:^|\/)(?:\.env(?:\.(?!example$|sample$|template$|dist$)[A-Za-z0-9_.-]+)?|\.envrc|\.npmrc|\.pypirc|\.netrc|\.git-credentials|\.pgpass|credentials(?:\.json)?|kubeconfig|id_(?:rsa|dsa|ecdsa|ed25519)|[^/]+\.(?:pem|key|p12|pfx|jks|keystore))$/i;

const SHELL_READS_SECRET_FILE =
  /\b(?:cat|less|more|head|tail|bat|type|strings|xxd|base64|source|\.)\s+[^|;&]*?(?:\.env(?:\.[A-Za-z0-9_-]+)?|\.npmrc|\.pypirc|\.netrc|\.git-credentials|id_(?:rsa|ed25519)|\.pem|\.key)\b|^\s*(?:printenv|env)\s*(?:$|\|)/i;

/** The harnesses' shell tools, in lower case. */
export const SHELL_TOOLS = new Set([
  "bash",
  "shell",
  "run_shell_command",
  "exec_command",
  "local_shell",
  "shell_command",
  "powershell",
  "run_in_terminal",
]);
export const PATH_KEYS = ["file_path", "path", "notebook_path", "filePath"];
/** Tool input keys that carry file contents. */
const FILE_CONTENT_KEYS = [
  ...["content", "new_string", "old_string", "new_source", "edits"],
  ...["file_text", "old_str", "new_str", "newString", "oldString", "patch", "input"],
];
/** Tool input keys that can hold a patch, as such or in a shell command. */
export const PATCH_KEYS = ["input", "patch", "command", "cmd"];
/** How Codex (`call_id`) and Copilot (`toolCallId`) name the tool call a record is about. */
const CALL_ID_KEYS = ["call_id", "toolCallId", "tool_call_id"];
/** Where those records carry a tool call's result. */
export const RESULT_KEYS = [
  ...["output", "result", "content", "detailedContent", "aggregated_output", "formatted_output"],
  ...["stdout", "stderr", "toolResult"],
];

/** How many values were replaced. */
export class Counter {
  total = 0;

  add(kind: string): string {
    this.total += 1;
    return `[REDACTED:${kind}]`;
  }

  /** A marker in place of `current`, counted unless it is a marker already. */
  withhold(current: unknown, kind: string): string {
    if (typeof current === "string" && REDACTED.test(current)) return current;
    return this.add(kind);
  }
}

/** Every known token format and every secret assignment in `text`, replaced by a marker. */
export function redactText(text: string, counter: Counter): string {
  let out = text;
  for (const rule of RULES) {
    out = out.replace(rule.pattern, (...args: unknown[]) => {
      if (!rule.group) return counter.add(rule.kind);
      // Every grouped rule's groups cover its whole match: keep the others, replace this one.
      const groups = args.slice(1, -2) as (string | undefined)[];
      const before = groups.slice(0, rule.group - 1).join("");
      const after = groups.slice(rule.group).join("");
      return before + counter.add(rule.kind) + after;
    });
  }
  return out.replace(ASSIGNMENT, (match: string, name: string, sep: string, value: string) =>
    PLACEHOLDER.test(value) ? match : name + sep + counter.add("secret_assignment"),
  );
}

function namedSecret(key: string, value: string): boolean {
  return SECRET_NAME.test(key) && value.length >= 6 && !PLACEHOLDER.test(value);
}

/** A JSON value with every string redacted; a string under a key that names a secret goes whole. */
export function redactValue(value: unknown, counter: Counter): unknown {
  if (typeof value === "string") return redactText(value, counter);
  if (Array.isArray(value)) return value.map((item) => redactValue(item, counter));
  if (value && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [key, item] of Object.entries(value)) {
      out[key] =
        typeof item === "string" && namedSecret(key, item)
          ? counter.withhold(item, "secret_field")
          : redactValue(item, counter);
    }
    return out;
  }
  return value;
}

/** Whether `path` names a file whose contents are secrets as a whole (`.env`, a private key). */
export function secretFile(path: string): boolean {
  return SECRET_FILES.test(path.replace(/\\/g, "/"));
}

function touchesSecrets(name: string, input: unknown): boolean {
  if (typeof input === "string") return patchesSecrets(input);
  if (!input || typeof input !== "object") return false;
  const fields = input as Record<string, unknown>;
  for (const key of PATH_KEYS) {
    const path = fields[key];
    if (typeof path === "string" && secretFile(path)) return true;
  }
  if (PATCH_KEYS.some((key) => patchesSecrets(fields[key]))) return true;
  const command = fields.command ?? fields.cmd;
  const text = Array.isArray(command) ? command.join(" ") : command;
  return (
    SHELL_TOOLS.has(name.toLowerCase()) && typeof text === "string" && SHELL_READS_SECRET_FILE.test(text)
  );
}

/** Whether a patch, or a shell command (as text or as a list) with one in it, names a secrets file. */
function patchesSecrets(value: unknown): boolean {
  const text = Array.isArray(value) ? value.join("\n") : value;
  return typeof text === "string" && patchPaths(text).some(secretFile);
}

function withholdPatches(fields: Fields, counter: Counter): void {
  for (const key of PATCH_KEYS)
    if (patchesSecrets(fields[key])) fields[key] = counter.withhold(fields[key], "secrets_file");
}

export type Fields = Record<string, unknown>;

/** The JSON object `text` holds (Codex writes a call's arguments as a string). */
function parsedObject(text: unknown): Fields | undefined {
  if (typeof text !== "string" || !text.trimStart().startsWith("{")) return undefined;
  try {
    const value = JSON.parse(text) as unknown;
    return value && typeof value === "object" && !Array.isArray(value) ? (value as Fields) : undefined;
  } catch {
    return undefined;
  }
}

/** Every object in a record that names a tool call the way Codex or Copilot does, with the call's id. */
export function callRecords(value: unknown, found: [string, Fields][] = []): [string, Fields][] {
  if (Array.isArray(value)) for (const item of value) callRecords(item, found);
  else if (value && typeof value === "object") {
    const fields = value as Fields;
    const id = CALL_ID_KEYS.map((key) => fields[key]).find((v) => typeof v === "string");
    if (typeof id === "string") found.push([id, fields]);
    for (const item of Object.values(fields)) if (item && typeof item === "object") callRecords(item, found);
  }
  return found;
}

/**
 * The key and the value of a call's input: `arguments` or `input`, parsed when it is a JSON string, else the
 * object itself (Codex's command events carry `command` next to the id).
 */
export function callInput(call: Fields): [string, unknown] {
  for (const key of ["arguments", "input", "action"])
    if (key in call) return [key, parsedObject(call[key]) ?? call[key]];
  return ["", call];
}

function callTouchesSecrets(call: Fields): boolean {
  const [key, input] = callInput(call);
  let name = call.name ?? call.toolName;
  if (name == null && (key === "action" || "command" in call)) name = "shell";
  return touchesSecrets(typeof name === "string" ? name : "", input);
}

/** A secrets-file call's input with the file contents it carries replaced whole. */
function withholdInput(input: unknown, counter: Counter): unknown {
  if (input && typeof input === "object" && !Array.isArray(input)) {
    const fields = input as Fields;
    for (const key of FILE_CONTENT_KEYS)
      if (key in fields) fields[key] = counter.withhold(fields[key], "secrets_file");
    withholdPatches(fields, counter);
    return fields;
  }
  return touchesSecrets("", input) ? counter.withhold(input, "secrets_file") : input;
}

/** The contents a Codex or Copilot record about a secrets-file call carries, replaced whole. */
function withholdCall(call: Fields, counter: Counter): void {
  const [key, input] = callInput(call);
  if (key) {
    const clean = withholdInput(input, counter);
    const wasText = typeof call[key] === "string" && typeof clean === "object";
    call[key] = wasText ? JSON.stringify(clean) : clean;
  } else withholdPatches(call, counter);
  for (const result of RESULT_KEYS)
    if (call[result] != null) call[result] = counter.withhold(call[result], "secrets_file");
}

export function blocks(record: unknown): Record<string, unknown>[] {
  const message =
    record && typeof record === "object" ? (record as Record<string, unknown>).message : undefined;
  const content =
    message && typeof message === "object" ? (message as Record<string, unknown>).content : undefined;
  return Array.isArray(content)
    ? (content.filter((b) => b && typeof b === "object") as Record<string, unknown>[])
    : [];
}

/** The ids of the tool calls in `records` that read or write a secrets file. */
export function secretToolUses(records: unknown[]): Set<string> {
  const ids = new Set<string>();
  for (const record of records) {
    for (const block of blocks(record)) {
      if (block.type === "tool_use" && touchesSecrets(String(block.name ?? ""), block.input))
        ids.add(String(block.id));
    }
    for (const [id, call] of callRecords(record)) if (callTouchesSecrets(call)) ids.add(id);
  }
  return ids;
}

function withholdSecretFiles(record: unknown, ids: Set<string>, counter: Counter): unknown {
  if (!record || typeof record !== "object" || !ids.size) return record;
  let hit = false;
  for (const block of blocks(record)) {
    if (
      block.type === "tool_use" &&
      ids.has(String(block.id)) &&
      block.input &&
      typeof block.input === "object"
    ) {
      withholdInput(block.input, counter);
    }
    if (block.type === "tool_result" && ids.has(String(block.tool_use_id))) {
      block.content = counter.withhold(block.content, "secrets_file");
      hit = true;
    }
  }
  const top = record as Record<string, unknown>;
  if (hit && "toolUseResult" in top) top.toolUseResult = counter.withhold(top.toolUseResult, "secrets_file");
  for (const [id, call] of callRecords(record)) if (ids.has(id)) withholdCall(call, counter);
  return record;
}

export interface Redacted {
  /** The redacted JSONL, one record per line, ending in a newline. */
  text: string;
  entries: number;
  redactions: number;
  /** The tool calls in these lines that touch a secrets file: their results may be in later lines. */
  secretIds: string[];
}

/**
 * Redact JSONL transcript lines: per line, the parsed record (a line that is not JSON as text). Blank lines are
 * dropped. `secretIds` adds tool calls known from earlier lines to touch a secrets file.
 */
export function redactJsonl(lines: string[], secretIds: Set<string> = new Set()): Redacted {
  const counter = new Counter();
  const parsed = lines
    .filter((line) => line.trim())
    .map((line) => {
      try {
        return { record: JSON.parse(line) as unknown };
      } catch {
        return { line };
      }
    });
  const found = secretToolUses(parsed.flatMap((p) => ("record" in p ? [p.record] : [])));
  const ids = new Set([...found, ...secretIds]);
  const out = parsed.map((p) =>
    "record" in p
      ? JSON.stringify(redactValue(withholdSecretFiles(p.record, ids, counter), counter))
      : redactText(p.line, counter),
  );
  return {
    text: out.map((line) => `${line}\n`).join(""),
    entries: out.length,
    redactions: counter.total,
    secretIds: [...found],
  };
}

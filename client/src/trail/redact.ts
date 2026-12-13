// Secret redaction for the decision trail (#678): what the CLI removes from a transcript before it leaves the
// laptop. tempa-api scans every segment again with the same rules (api/tempa_api/redaction.py), so keep both in
// step. Pure.
//
// gitleaks-style token formats, plus `.env`-style assignments to a name that says it holds a secret. A
// transcript line is JSON: every string in it is scanned on its own, a string under a key that names a secret is
// replaced whole, and the contents of a secrets file a tool read, printed or wrote are replaced whole. Each
// replacement is `[REDACTED:<kind>]`, counted; the value is never kept.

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
    pattern: /(\b[a-z][a-z0-9+.-]*:\/\/[^\s:/@"']+:)(?!\[REDACTED:)([^\s@/"']{3,})(@)/gi,
    group: 2,
  },
];

const ASSIGNMENT = new RegExp(
  `(?<![A-Za-z0-9])([A-Za-z0-9_.-]*${SECRET_NAME_SOURCE}[A-Za-z0-9_.-]*)(\\\\?["']?\\s*[:=]\\s*\\\\?["']?)([^\\s"'\`,;\\\\]{6,})`,
  "gi",
);

const SECRET_FILES =
  /(?:^|\/)(?:\.env(?:\.(?!example$|sample$|template$|dist$)[A-Za-z0-9_.-]+)?|\.envrc|\.npmrc|\.pypirc|\.netrc|\.git-credentials|\.pgpass|credentials(?:\.json)?|kubeconfig|id_(?:rsa|dsa|ecdsa|ed25519)|[^/]+\.(?:pem|key|p12|pfx|jks|keystore))$/i;

const SHELL_READS_SECRET_FILE =
  /\b(?:cat|less|more|head|tail|bat|type|strings|xxd|base64|source|\.)\s+[^|;&]*?(?:\.env(?:\.[A-Za-z0-9_-]+)?|\.npmrc|\.pypirc|\.netrc|\.git-credentials|id_(?:rsa|ed25519)|\.pem|\.key)\b|^\s*(?:printenv|env)\s*(?:$|\|)/i;

const SHELL_TOOLS = new Set(["Bash", "shell", "run_shell_command", "exec_command", "local_shell"]);
const FILE_CONTENT_KEYS = ["content", "new_string", "old_string", "new_source", "edits"];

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
  if (!input || typeof input !== "object") return false;
  const fields = input as Record<string, unknown>;
  for (const key of ["file_path", "path", "notebook_path"]) {
    const path = fields[key];
    if (typeof path === "string" && secretFile(path)) return true;
  }
  const command = fields.command ?? fields.cmd;
  const text = Array.isArray(command) ? command.join(" ") : command;
  return SHELL_TOOLS.has(name) && typeof text === "string" && SHELL_READS_SECRET_FILE.test(text);
}

function blocks(record: unknown): Record<string, unknown>[] {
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
      const input = block.input as Record<string, unknown>;
      for (const key of FILE_CONTENT_KEYS)
        if (key in input) input[key] = counter.withhold(input[key], "secrets_file");
    }
    if (block.type === "tool_result" && ids.has(String(block.tool_use_id))) {
      block.content = counter.withhold(block.content, "secrets_file");
      hit = true;
    }
  }
  const top = record as Record<string, unknown>;
  if (hit && "toolUseResult" in top) top.toolUseResult = counter.withhold(top.toolUseResult, "secrets_file");
  return record;
}

export interface Redacted {
  /** The redacted JSONL, one record per line, ending in a newline. */
  text: string;
  entries: number;
  redactions: number;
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
  const ids = new Set([
    ...secretToolUses(parsed.flatMap((p) => ("record" in p ? [p.record] : []))),
    ...secretIds,
  ]);
  const out = parsed.map((p) =>
    "record" in p
      ? JSON.stringify(redactValue(withholdSecretFiles(p.record, ids, counter), counter))
      : redactText(p.line, counter),
  );
  return { text: out.map((line) => `${line}\n`).join(""), entries: out.length, redactions: counter.total };
}

"""Secret redaction for decision trails (#678): what tempa-api removes from a transcript before it is stored.

The CLI redacts before it uploads (`client/src/trail/redact.ts`); tempa-api scans every segment again with
these rules, so a CLI that missed one, or an older CLI, still never gets a secret into storage. Pure.

The rules follow gitleaks' well-known token formats (cloud and SaaS keys, tokens, private keys, JWTs,
credentials in URLs and authorization headers) plus `.env`-style assignments to a key whose name says it holds
a secret (`DB_PASSWORD=...`, `"api_key": "..."`). A transcript line is JSON: every string in it is scanned on
its own (so an escaped quote or newline does not hide a value), and a string under a key that names a secret
is replaced whole. The contents of a secrets file (`.env`, a private key, `.npmrc`, ...) that a tool read or
wrote are replaced whole, whatever they hold. Each replacement is a marker `[REDACTED:<kind>]` and counted;
the value itself is never kept or logged.
"""

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

MARK = "[REDACTED:{kind}]"
REDACTED = re.compile(r"\[REDACTED:[a-z_]+\]")


@dataclass(frozen=True)
class Rule:
    kind: str
    pattern: re.Pattern[str]
    group: int = 0
    """The group replaced by the marker; 0 is the whole match."""


LONE_SURROGATE = re.compile("[\ud800-\udfff]")
"""Half a character: text cut in the middle of an emoji. JSON can escape it, UTF-8 cannot hold it."""

MAX_DEPTH = 100
"""How deep a record may nest to be read as one; deeper is handled as text."""


def escape_surrogates(text: str) -> str:
    """`text` with every lone surrogate as its JSON escape: a JSON record stays the same record, and any other
    text stays readable. Text without one is not changed."""
    return LONE_SURROGATE.sub(lambda m: f"\\u{ord(m.group()):04x}", text)


def _no_json(name: str) -> Any:
    raise ValueError(f"{name} is no JSON")


def _too_deep(value: Any) -> bool:
    level = [value]
    for _ in range(MAX_DEPTH):
        inner = [v.values() if isinstance(v, dict) else v for v in level if isinstance(v, dict | list)]
        level = [item for items in inner for item in items]
        if not level:
            return False
    return True


def parse_json(text: str) -> Any:
    """`text` as JSON, or a ValueError: also for `NaN` and `Infinity`, which Python takes and JSON does not
    have, and for a value nested deeper than `MAX_DEPTH`."""
    try:
        value = json.loads(text, parse_constant=_no_json)
    except RecursionError as exc:
        raise ValueError("nested too deep") from exc
    if text.count("[") + text.count("{") > MAX_DEPTH and _too_deep(value):
        raise ValueError("nested too deep")
    return value


def _dump(value: Any) -> str:
    return escape_surrogates(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


PLACEHOLDER = re.compile(
    r"^(?:<.*>|\$\{?.*|\{\{.*|%\(?.*|x{3,}|\*{3,}|\.{3,}|changeme|password|secret|example|redacted|"
    r"your[_-].*|none|null|true|false|undefined|\[REDACTED:.*|"
    r"(?:os\.|process\.|env\.|settings\.|config\.|self\.|getenv|secrets\.).*)$",
    re.IGNORECASE,
)
"""Values that are references or stand-ins, not secrets: never redacted by the assignment rule."""

SECRET_NAME = re.compile(
    r"(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|client[_-]?secret|"
    r"credentials?|auth[_-]?key|session[_-]?key|signing[_-]?key|encryption[_-]?key|passphrase)",
    re.IGNORECASE,
)
"""A key whose name says its value is a secret."""

RULES: tuple[Rule, ...] = (
    Rule(
        "private_key",
        re.compile(
            r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?"
            r"(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\Z)"
        ),
    ),
    Rule("aws_access_key", re.compile(r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA)[0-9A-Z]{16}\b")),
    Rule(
        "aws_secret_key",
        re.compile(r"(?i)(aws_secret_access_key\s*[=:]\s*[\"']?)([A-Za-z0-9/+]{40})"),
        group=2,
    ),
    Rule("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b")),
    Rule("gitlab_token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    Rule("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    Rule("openai_key", re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{32,}")),
    Rule("slack_token", re.compile(r"\bxox[abposre]-[A-Za-z0-9-]{10,}")),
    Rule("slack_webhook", re.compile(r"https://hooks\.slack\.com/(?:services|workflows)/[A-Za-z0-9/_-]+")),
    Rule("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    Rule(
        "stripe_key", re.compile(r"\b(?:(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,}|whsec_[0-9A-Za-z]{16,})\b")
    ),
    Rule("npm_token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    Rule("pypi_token", re.compile(r"\bpypi-[A-Za-z0-9_-]{50,}")),
    Rule("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    Rule(
        "authorization",
        re.compile(r"(?i)(\bauthorization\s*[:=]\s*[\"']?(?:bearer|basic|token)\s+)([A-Za-z0-9._~+/=-]{8,})"),
        group=2,
    ),
    Rule("bearer_token", re.compile(r"(?i)(\bbearer\s+)([A-Za-z0-9._~+/=-]{20,})"), group=2),
    Rule(
        "url_credentials",
        re.compile(r"([a-z0-9+.-]://[^\s:/@\"']+:)(?!\[REDACTED:)([^\s@/\"']{3,})(@)"),
        group=2,
    ),
)
"""Known token formats, gitleaks-style: each match is replaced by a marker."""

ASSIGNMENT = re.compile(
    r"(?i)(" + SECRET_NAME.pattern + r"[A-Za-z0-9_.-]{0,200})"
    r"(\\?[\"']?\s*[:=]\s*\\?[\"']?)([^\s\"'`,;\\]{6,})"
)
"""`NAME=value`, `name: value` and `"name": "value"` in text, where the name says it is a secret."""

SECRET_FILES = re.compile(
    r"(?:^|/)(?:\.env(?:\.(?!example$|sample$|template$|dist$)[A-Za-z0-9_.-]+)?|\.envrc|\.npmrc|\.pypirc|"
    r"\.netrc|\.git-credentials|\.pgpass|credentials(?:\.json)?|kubeconfig|id_(?:rsa|dsa|ecdsa|ed25519)|"
    r"[^/]+\.(?:pem|key|p12|pfx|jks|keystore))$",
    re.IGNORECASE,
)
"""Files whose contents are secrets as a whole: a tool that reads or writes one has its contents replaced."""

SHELL_READS_SECRET_FILE = re.compile(
    r"\b(?:cat|less|more|head|tail|bat|type|strings|xxd|base64|source|\.)\s+[^|;&]*?"
    r"(?:\.env(?:\.[A-Za-z0-9_-]+)?|\.npmrc|\.pypirc|\.netrc|\.git-credentials|id_(?:rsa|ed25519)|\.pem|\.key)\b"
    r"|^\s*(?:printenv|env)\s*(?:$|\|)",
    re.IGNORECASE,
)
"""A shell command that prints a secrets file or the whole environment."""

PATCH_FILE = re.compile(r"^[ \t]*\*\*\* (?:(?:Add|Update|Delete) File|Move to):(.*)$", re.MULTILINE)
"""The files an apply_patch text touches (`client/src/patch.ts`)."""

PATCH_KEYS = ("input", "patch", "command", "cmd")
"""Tool input keys that can hold a patch, as such or in a shell command."""

SHELL_TOOLS = frozenset(
    ("bash", "shell", "run_shell_command", "exec_command", "local_shell", "shell_command", "powershell")
    + ("run_in_terminal",)
)
"""The harnesses' shell tools, in lower case."""

PATH_KEYS = ("file_path", "path", "notebook_path", "filePath")

FILE_CONTENT_KEYS = ("content", "new_string", "old_string", "new_source", "edits") + (
    "file_text",
    "old_str",
    "new_str",
    "newString",
    "oldString",
    "patch",
    "input",
)
"""Tool input keys that carry file contents (Write, Edit, MultiEdit, NotebookEdit and the other
harnesses')."""

CALL_ID_KEYS = ("call_id", "toolCallId", "tool_call_id")
"""How Codex (`call_id`) and Copilot (`toolCallId`) name the tool call a record is about."""

RESULT_KEYS = ("output", "result", "content", "detailedContent", "aggregated_output", "formatted_output") + (
    "stdout",
    "stderr",
    "toolResult",
)
"""Where those records carry a tool call's result."""


@dataclass
class Counter:
    """How many values were replaced, per kind."""

    kinds: dict[str, int] = field(default_factory=dict)

    def add(self, kind: str) -> str:
        self.kinds[kind] = self.kinds.get(kind, 0) + 1
        return MARK.format(kind=kind)

    def withhold(self, current: Any, kind: str) -> str:
        """A marker in place of `current`, counted unless it is a marker already (redacted before)."""
        if isinstance(current, str) and REDACTED.fullmatch(current):
            return current
        return self.add(kind)

    @property
    def total(self) -> int:
        return sum(self.kinds.values())


def _sub(rule: Rule, counter: Counter) -> Callable[[re.Match[str]], str]:
    def replace(m: re.Match[str]) -> str:
        if rule.group == 0:
            return counter.add(rule.kind)
        start, end = m.start(rule.group) - m.start(), m.end(rule.group) - m.start()
        text = m.group(0)
        return text[:start] + counter.add(rule.kind) + text[end:]

    return replace


def _assignment(counter: Counter) -> Callable[[re.Match[str]], str]:
    def replace(m: re.Match[str]) -> str:
        value = m.group(3)
        if PLACEHOLDER.match(value):
            return m.group(0)
        return m.group(1) + m.group(2) + counter.add("secret_assignment")

    return replace


def redact_text(text: str, counter: Counter) -> str:
    """Every known token format and every secret assignment in `text`, replaced by a marker."""
    for rule in RULES:
        text = rule.pattern.sub(_sub(rule, counter), text)
    return ASSIGNMENT.sub(_assignment(counter), text)


def _named_secret(key: str, value: str) -> bool:
    """A string under a key that names a secret, long enough to be one and not a stand-in."""
    return bool(SECRET_NAME.search(key)) and len(value) >= 6 and not PLACEHOLDER.match(value)


def redact_value(value: Any, counter: Counter) -> Any:
    """A JSON value with every string redacted; a string under a key that names a secret goes whole."""
    if isinstance(value, str):
        return redact_text(value, counter)
    if isinstance(value, list):
        return [redact_value(item, counter) for item in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if isinstance(item, str) and _named_secret(str(key), item):
                out[key] = counter.withhold(item, "secret_field")
            else:
                out[key] = redact_value(item, counter)
        return out
    return value


def secret_file(path: str) -> bool:
    """Whether `path` names a file whose contents are secrets as a whole (`.env`, a private key)."""
    return bool(SECRET_FILES.search(PurePosixPath(path.replace("\\", "/")).as_posix()))


def _touches_secrets(name: str, tool_input: Any) -> bool:
    """Whether a tool call reads or writes a secrets file, or prints the environment."""
    if isinstance(tool_input, str):
        return _patches_secrets(tool_input)
    if not isinstance(tool_input, dict):
        return False
    for key in PATH_KEYS:
        path = tool_input.get(key)
        if isinstance(path, str) and secret_file(path):
            return True
    if any(_patches_secrets(tool_input.get(key)) for key in PATCH_KEYS):
        return True
    command = tool_input.get("command", tool_input.get("cmd"))
    if isinstance(command, list):
        command = " ".join(str(part) for part in command)
    return (
        name.lower() in SHELL_TOOLS
        and isinstance(command, str)
        and (bool(SHELL_READS_SECRET_FILE.search(command)))
    )


def _patches_secrets(value: Any) -> bool:
    """Whether a patch, or a shell command (as text or as a list) with one in it, names a secrets file."""
    text = "\n".join(str(part) for part in value) if isinstance(value, list) else value
    return isinstance(text, str) and any(secret_file(path.strip()) for path in PATCH_FILE.findall(text))


def _withhold_patches(fields: dict[str, Any], counter: Counter) -> None:
    for key in PATCH_KEYS:
        if _patches_secrets(fields.get(key)):
            fields[key] = counter.withhold(fields[key], "secrets_file")


def _object(text: Any) -> dict[str, Any] | None:
    """The JSON object `text` holds (Codex writes a call's arguments as a string), or None."""
    if not isinstance(text, str) or not text.lstrip().startswith("{"):
        return None
    try:
        value = parse_json(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _call_records(value: Any) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every object in a record that names a tool call the way Codex or Copilot does, with the call's id."""
    if isinstance(value, list):
        for item in value:
            yield from _call_records(item)
    elif isinstance(value, dict):
        for key in CALL_ID_KEYS:
            if isinstance(value.get(key), str):
                yield value[key], value
                break
        for item in value.values():
            if isinstance(item, dict | list):
                yield from _call_records(item)


def _call_input(call: dict[str, Any]) -> tuple[str, Any]:
    """The key and the value of a call's input: `arguments` or `input`, parsed when it is a JSON string, else
    the object itself (Codex's command events carry `command` next to the id)."""
    for key in ("arguments", "input", "action"):
        if key in call:
            return key, _object(call[key]) or call[key]
    return "", call


def _call_touches_secrets(call: dict[str, Any]) -> bool:
    key, tool_input = _call_input(call)
    name = call.get("name") or call.get("toolName")
    if name is None and (key == "action" or "command" in call):
        name = "shell"
    return _touches_secrets(str(name or ""), tool_input)


def _withhold_input(tool_input: Any, counter: Counter) -> Any:
    """A secrets-file call's input with the file contents it carries replaced whole."""
    if isinstance(tool_input, dict):
        for key in FILE_CONTENT_KEYS:
            if key in tool_input:
                tool_input[key] = counter.withhold(tool_input[key], "secrets_file")
        _withhold_patches(tool_input, counter)
        return tool_input
    return counter.withhold(tool_input, "secrets_file") if _touches_secrets("", tool_input) else tool_input


def _withhold_call(call: dict[str, Any], counter: Counter) -> None:
    """The contents a Codex or Copilot record about a secrets-file call carries, replaced whole."""
    key, tool_input = _call_input(call)
    if key:
        clean = _withhold_input(tool_input, counter)
        parsed = isinstance(call[key], str) and isinstance(clean, dict)
        call[key] = _dump(clean) if parsed else clean
    else:
        _withhold_patches(call, counter)
    for result in RESULT_KEYS:
        if result in call and call[result] is not None:
            call[result] = counter.withhold(call[result], "secrets_file")


def _blocks(record: Any) -> list[Any]:
    """The content blocks of a Claude Code transcript record (`message.content` when it is a list)."""
    message = record.get("message") if isinstance(record, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    return content if isinstance(content, list) else []


def secret_tool_uses(records: list[Any]) -> set[str]:
    """The ids of the tool calls in `records` that read or write a secrets file."""
    ids: set[str] = set()
    for record in records:
        for block in _blocks(record):
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_use"
                and _touches_secrets(str(block.get("name", "")), block.get("input"))
            ):
                ids.add(str(block.get("id")))
        ids.update(call_id for call_id, call in _call_records(record) if _call_touches_secrets(call))
    return ids


def _withhold_secret_files(record: Any, ids: set[str], counter: Counter) -> Any:
    """The record with the contents a secrets-file tool call carries replaced whole: its file contents in
    the call's input, its result, and Claude Code's `toolUseResult` copy of it."""
    if not isinstance(record, dict) or not ids:
        return record
    hit = False
    for block in _blocks(record):
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use" and str(block.get("id")) in ids:
            tool_input = block.get("input")
            if isinstance(tool_input, dict):
                _withhold_input(tool_input, counter)
        if block.get("type") == "tool_result" and str(block.get("tool_use_id")) in ids:
            block["content"] = counter.withhold(block.get("content"), "secrets_file")
            hit = True
    if hit and "toolUseResult" in record:
        record["toolUseResult"] = counter.withhold(record["toolUseResult"], "secrets_file")
    for call_id, call in list(_call_records(record)):
        if call_id in ids:
            _withhold_call(call, counter)
    return record


@dataclass(frozen=True)
class Redacted:
    text: str
    """The redacted JSONL, one record per line, ending in a newline."""
    entries: int
    redactions: int


def redact_jsonl(transcript: str, secret_ids: set[str] | None = None) -> Redacted:
    """Redact a JSONL transcript: per line, the parsed record (a line that is not JSON as text). Blank lines
    are dropped. `secret_ids` adds tool calls known from earlier segments to touch a secrets file."""
    counter = Counter()
    lines = [line for line in transcript.split("\n") if line.strip()]
    parsed: list[Any] = []
    for line in lines:
        try:
            parsed.append(parse_json(line))
        except ValueError:
            parsed.append(_NotJson(line))
    ids = secret_tool_uses([p for p in parsed if not isinstance(p, _NotJson)]) | (secret_ids or set())
    out: list[str] = []
    for record in parsed:
        if isinstance(record, _NotJson):
            out.append(escape_surrogates(redact_text(record.line, counter)))
            continue
        clean = redact_value(_withhold_secret_files(record, ids, counter), counter)
        out.append(_dump(clean))
    text = "".join(f"{line}\n" for line in out)
    return Redacted(text, len(out), counter.total)


@dataclass(frozen=True)
class _NotJson:
    line: str

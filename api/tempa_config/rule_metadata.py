"""The decision rules of a Rego bundle, with what their OPA `# METADATA` annotations say (#677).

A decision rule is one that gives the engine a decision: `decisions` (allow, ask or deny, with the reason the
developer sees), `guidances` and `guidance_activations` (guidance after a tool call). Each carries an OPA
annotation, YAML in the comments right above it:

    # METADATA
    # title: curl to another host
    # description: curl may only reach localhost and the policy server.
    # custom:
    #   decision: deny
    decisions contains decision if { ... }

`custom.decision` is deny, ask, guidance or allow; `custom.reason` the text the developer sees when the rule
does not spell it as a string literal (a guidance, a reason built with `sprintf`); `custom.id` an optional
stable id. The evidence report's appendix lists every rule with it; a rule without it is still listed, with
the decision and reason read from its code (`annotated: false`), and the config validator warns about it.

Pure: text in, rules out. The rule's code decides, not its comment: when both name a decision, the code's
wins and the validator warns that they differ.
"""

import json
import re
import textwrap
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

import yaml

from tempa_config.issues import Issue

DECISIONS = ("deny", "ask", "guidance", "allow")
"""What a decision rule can do, strictest first."""
GUIDANCE_RULES = ("guidances", "guidance_activations")

_HEAD = re.compile(r"^(?P<rule>decisions|guidances|guidance_activations)\s*(contains\b|\[)")
_ACTION = re.compile(r'"action"\s*:\s*"(?P<action>allow|ask|deny)"')
_MESSAGE = re.compile(r'"(?:reason|content)"\s*:\s*(?P<text>"(?:[^"\\\n]|\\.)*")')
_METADATA = "METADATA"
MAX_METADATA = 8192
"""Longest annotation read, in characters; a longer one is reported, not parsed."""
FIX = "add `# METADATA` with title, description and custom.decision (docs/policies.md)"


@dataclass(frozen=True)
class Rule:
    id: str
    file: str
    line: int
    title: str | None
    description: str | None
    decision: str | None
    message: str | None
    """The reason or guidance text the developer sees: the rule's string literal, else `custom.reason`."""
    annotated: bool
    problems: tuple[str, ...] = ()

    def json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "file": self.file,
            "line": self.line,
            "title": self.title,
            "description": self.description,
            "decision": self.decision,
            "message": self.message,
            "annotated": self.annotated,
        }


def _body(lines: list[str], head: int) -> str:
    """The rule's text: its head line, and on to the closing brace at the start of a line if it opens one."""
    if not lines[head].split("#", 1)[0].rstrip().endswith("{"):
        return lines[head]
    end = next((i for i in range(head + 1, len(lines)) if lines[i].startswith("}")), len(lines) - 1)
    return "\n".join(lines[head : end + 1])


def _annotation(lines: list[str], head: int) -> str | None:
    """The YAML of the `# METADATA` block in the comments right above the rule, or None without one."""
    start = head
    while start > 0 and lines[start - 1].startswith("#"):
        start -= 1
    block = lines[start:head]
    marker = next(
        (i for i in range(len(block) - 1, -1, -1) if block[i].lstrip("#").strip() == _METADATA), None
    )
    if marker is None:
        return None
    return textwrap.dedent("\n".join(line[1:] for line in block[marker + 1 :]))


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _read_annotation(text: str) -> tuple[dict[str, Any], list[str]]:
    if len(text) > MAX_METADATA:
        return {}, [f"its METADATA is longer than {MAX_METADATA} characters"]
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return {}, ["its METADATA is not YAML"]
    if not isinstance(data, dict):
        return {}, ["its METADATA is not YAML with title, description and custom"]
    custom = data.get("custom")
    return data | {"custom": custom if isinstance(custom, dict) else {}}, []


def _problems(data: dict[str, Any], declared: Any, derived: str | None) -> list[str]:
    problems = []
    if not _text(data.get("title")):
        problems.append("its METADATA has no title")
    if not _text(data.get("description")):
        problems.append("its METADATA has no description")
    if declared not in DECISIONS:
        problems.append("its METADATA needs custom.decision: deny, ask, guidance or allow")
    elif derived is not None and declared != derived:
        problems.append(f"its METADATA says custom.decision {declared}, but the rule decides {derived}")
    return problems


def _rule(file: str, lines: list[str], head: int, rule_name: str, number: int) -> Rule:
    body = _body(lines, head)
    action = _ACTION.search(body)
    derived = "guidance" if rule_name in GUIDANCE_RULES else (action.group("action") if action else None)
    literal = _MESSAGE.search(body)
    message = json.loads(literal.group("text")) if literal else None
    default_id = f"{PurePosixPath(file).stem}#{number}"
    text = _annotation(lines, head)
    if text is None:
        return Rule(default_id, file, head + 1, None, None, derived, message, annotated=False)
    data, problems = _read_annotation(text)
    custom: dict[str, Any] = data.get("custom", {})
    if not problems:
        problems = _problems(data, custom.get("decision"), derived)
    declared = custom.get("decision")
    return Rule(
        id=_text(custom.get("id")) or default_id,
        file=file,
        line=head + 1,
        title=_text(data.get("title")),
        description=_text(data.get("description")),
        decision=derived or (declared if declared in DECISIONS else None),
        message=message or _text(custom.get("reason")),
        annotated=True,
        problems=tuple(problems),
    )


def rules_in(file: str, source: str) -> list[Rule]:
    """The decision rules of one module, in source order."""
    lines = source.splitlines()
    rules: list[Rule] = []
    for head, line in enumerate(lines):
        match = _HEAD.match(line)
        if match:
            rules.append(_rule(file, lines, head, match.group("rule"), len(rules) + 1))
    return rules


def rules_of(files: Mapping[str, str]) -> list[Rule]:
    """The decision rules of a bundle's rule files (path in the bundle to source), by file and line."""
    return [rule for file in sorted(files) for rule in rules_in(file, files[file])]


def metadata_issues(path: str, source: str) -> list[Issue]:
    """Warnings for one rule file of a tenant's bundle: one for all its rules without METADATA, one per rule
    whose METADATA is incomplete or contradicts the rule. Never an error: a rule works without it."""
    rules = rules_in(path, source)
    bare = [r.line for r in rules if not r.annotated]
    issues = []
    if bare:
        count = f"{len(bare)} decision rule{'s' if len(bare) > 1 else ''}"
        verb = "have" if len(bare) > 1 else "has"
        lines = ", ".join(str(n) for n in bare)
        issues.append(
            Issue(
                path,
                bare[0],
                f"{count} {verb} no `# METADATA` (line{'s' if len(bare) > 1 else ''} {lines}): the evidence "
                f"report describes {'them' if len(bare) > 1 else 'it'} from the code only; {FIX}",
                "warning",
            )
        )
    for rule in rules:
        issues += [Issue(path, rule.line, f"decision rule: {p}; {FIX}", "warning") for p in rule.problems]
    return issues

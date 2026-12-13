"""Sample events of a policy bundle (TEMPA-087): `policies/<bundle>/samples.yaml`.

A bundle keeps tool events with the decision they should get, as regression tests: the draft's test runner
(`tempa_api.services.policy_tests`) evaluates them with the real policy engine against a node's profile, and
every change to a draft runs them again, so a failing expectation shows up as an issue. This module is the
file's format and the expectation check. Pure: no I/O.

```yaml
node: team-platform            # optional: the node whose profile the samples run against
samples:
  - name: pip is refused       # unique in the file
    command: pip install requests   # a shell command (tool Bash, kind shell) ...
    expect: deny               # allow, ask, deny, guidance or defer
    reason: uv                 # optional: words the reason contains
  - name: pyproject edits get guidance
    tool: Edit                 # ... or any tool: name, kind, type, input, response
    type: tool.post
    input: {file_path: /workspace/pyproject.toml}
    expect: guidance
    guidance: uv add           # optional: words the guidance contains
    policy_ids: [py_uv]        # optional: ids the decision names (each of them)
```
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from tempa_config.yaml_lines import YamlError, line_of, load_yaml

SAMPLES_FILE = "samples.yaml"
MAX_SAMPLES = 200
MAX_TEXT = 4096

Expect = Literal["allow", "ask", "deny", "guidance", "defer"]
ToolKind = Literal["shell", "read", "write", "edit", "search", "fetch", "mcp", "agent", "other"]
"""Tempa's tool vocabulary (`tempa_api.tool_kinds.ToolKind`; a test keeps them in step)."""
SHELL_TOOL = "Bash"


class Sample(BaseModel):
    """One tool event and what it should get. `command` is short for a shell call (`tool: Bash`, kind
    `shell`, `input.command`); otherwise `tool` names the harness's tool."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    command: str | None = Field(default=None, min_length=1, max_length=MAX_TEXT)
    tool: str | None = Field(default=None, min_length=1, max_length=200)
    kind: ToolKind | None = None
    type: Literal["tool.pre", "tool.post"] = "tool.pre"
    input: dict[str, Any] = Field(default_factory=dict)
    response: Any = None
    node: str | None = Field(default=None, min_length=1, max_length=64)
    """The node whose profile it runs against; default the file's `node`."""
    expect: Expect | None = None
    reason: str | None = Field(default=None, min_length=1, max_length=MAX_TEXT)
    guidance: str | None = Field(default=None, min_length=1, max_length=MAX_TEXT)
    policy_ids: list[str] | None = None

    @model_validator(mode="after")
    def _one_tool(self) -> "Sample":
        if (self.command is None) == (self.tool is None):
            raise ValueError("give command (a shell command) or tool (a tool name), not both")
        if self.command is not None and (self.kind not in (None, "shell") or self.input):
            raise ValueError("command is a shell call: leave kind and input out")
        return self

    def tool_json(self) -> dict[str, Any]:
        """The event's `tool` (schema/event.json)."""
        if self.command is not None:
            return {"name": SHELL_TOOL, "kind": "shell", "input": {"command": self.command}}
        tool: dict[str, Any] = {"name": self.tool, "input": self.input}
        if self.kind is not None:
            tool["kind"] = self.kind
        if self.response is not None:
            tool["response"] = self.response
        return tool

    def label(self) -> str:
        """What the event is, in a few words: the command, or the tool and its main input."""
        if self.command is not None:
            return self.command
        main = next((self.input[k] for k in ("command", "file_path", "url") if k in self.input), None)
        return f"{self.tool} {main}" if isinstance(main, str) else str(self.tool)


class SamplesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node: str | None = Field(default=None, min_length=1, max_length=64)
    samples: list[Sample] = Field(default_factory=list, max_length=MAX_SAMPLES)


@dataclass(frozen=True)
class Problem:
    line: int | None
    message: str


@dataclass(frozen=True)
class Parsed:
    file: SamplesFile | None
    """None when the file is not valid (`problems` say why)."""
    lines: tuple[int | None, ...]
    """The line of each sample, in order."""
    problems: tuple[Problem, ...]


def parse(text: str) -> Parsed:
    """`samples.yaml` checked against its format, with the line of each sample and of each problem."""
    try:
        data = load_yaml(text)
    except YamlError as exc:
        return Parsed(None, (), (Problem(exc.line, exc.message),))
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return Parsed(None, (), (Problem(1, "samples.yaml must be a mapping with samples: [...]"),))
    raw = data.get("samples")
    lines = tuple(line_of(data, ("samples", i)) for i in range(len(raw))) if isinstance(raw, list) else ()
    try:
        parsed = SamplesFile.model_validate(data)
    except ValidationError as exc:
        problems = []
        for error in exc.errors():
            loc = tuple(p for p in error["loc"] if isinstance(p, str | int))
            where = ".".join(str(p) for p in loc) or "file"
            message = str(error["msg"]).removeprefix("Value error, ")
            problems.append(Problem(line_of(data, loc), f"{where}: {message}"))
        return Parsed(None, lines, tuple(problems))
    seen: dict[str, int] = {}
    problems = []
    for i, sample in enumerate(parsed.samples):
        if sample.name in seen:
            problems.append(Problem(lines[i], f"samples.{i}.name: '{sample.name}' is used twice"))
        seen[sample.name] = i
    return Parsed(None if problems else parsed, lines, tuple(problems))


def failures(sample: Sample, decision: Mapping[str, Any]) -> list[str]:
    """What the decision (`schema/decision.json`) gets wrong against the sample's expectations; empty when
    it meets them all (or the sample expects nothing)."""
    out = []
    got = decision.get("decision")
    if sample.expect is not None and got != sample.expect:
        out.append(f"expected {sample.expect}, got {got}")
    reason = decision.get("reason") or ""
    if sample.reason is not None and sample.reason.lower() not in reason.lower():
        out.append(f"the reason does not say '{sample.reason}' (it is: {reason or 'none'})")
    guidance = decision.get("guidance") or ""
    if sample.guidance is not None and sample.guidance.lower() not in guidance.lower():
        out.append(f"the guidance does not say '{sample.guidance}'")
    ids = list(decision.get("policy_ids") or [])
    missing = [p for p in sample.policy_ids or [] if p not in ids]
    if missing:
        out.append(f"policy ids {', '.join(ids) or 'none'} do not include {', '.join(missing)}")
    return out


def expects(sample: Sample) -> bool:
    """Whether the sample checks anything (else it only shows what happens)."""
    return any(v is not None for v in (sample.expect, sample.reason, sample.guidance, sample.policy_ids))


def dump_sample(sample: Sample) -> dict[str, Any]:
    """The sample as samples.yaml holds it: only the fields it sets."""
    return sample.model_dump(mode="json", exclude_defaults=True)

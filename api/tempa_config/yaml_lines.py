"""YAML loading that remembers the line of every mapping key, for error messages."""

from typing import Any

import yaml


class LineDict(dict[str, Any]):
    """A dict that knows the 1-based line of each key and of itself."""

    line: int
    key_lines: dict[str, int]


class NoAliasLoader(yaml.SafeLoader):
    """`yaml.SafeLoader` without aliases (TEMPA-219): `*name` is refused while composing, before anything is
    expanded, so a few hundred bytes of nested aliases (a "billion laughs") cannot fill the memory. Anchors
    alone are harmless and still load. Every tenant-supplied YAML goes through this (`safe_load`)."""

    def compose_node(self, parent: yaml.Node | None, index: int) -> yaml.Node | None:
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()  # type: ignore[no-untyped-call]  # untyped in types-PyYAML
            raise yaml.composer.ComposerError(
                None, None, "YAML aliases (*name) are not supported; write the value out", event.start_mark
            )
        return super().compose_node(parent, index)


def safe_load(text: str | bytes) -> Any:
    """`yaml.safe_load` without aliases (`NoAliasLoader`); raises `yaml.YAMLError` like it."""
    return yaml.load(text, Loader=NoAliasLoader)  # noqa: S506 - SafeLoader subclass


class _LineLoader(NoAliasLoader):
    pass


def _construct_mapping(loader: _LineLoader, node: yaml.MappingNode) -> LineDict:
    loader.flatten_mapping(node)
    result = LineDict()
    result.line = node.start_mark.line + 1
    result.key_lines = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        result[str(key)] = loader.construct_object(value_node, deep=True)
        result.key_lines[str(key)] = key_node.start_mark.line + 1
    return result


_LineLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


class YamlError(Exception):
    def __init__(self, message: str, line: int | None) -> None:
        super().__init__(message)
        self.message = message
        self.line = line


def load_yaml(text: str) -> Any:
    try:
        return yaml.load(text, Loader=_LineLoader)  # noqa: S506 - SafeLoader subclass
    except yaml.MarkedYAMLError as exc:
        line = exc.problem_mark.line + 1 if exc.problem_mark else None
        raise YamlError(f"invalid YAML: {exc.problem or exc}", line) from exc
    except yaml.YAMLError as exc:
        raise YamlError(f"invalid YAML: {exc}", None) from exc


def line_of(data: Any, loc: tuple[str | int, ...]) -> int | None:
    """Best line for a location path inside loaded YAML: the deepest key we can find."""
    line = data.line if isinstance(data, LineDict) else None
    current = data
    for part in loc:
        if isinstance(current, LineDict) and isinstance(part, str):
            if part not in current:
                break
            line = current.key_lines.get(part, line)
            current = current[part]
        elif isinstance(current, list) and isinstance(part, int) and part < len(current):
            current = current[part]
            if isinstance(current, LineDict):
                line = current.line
        else:
            break
    return line

"""Policy bundle functions for different project types."""

import re
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Generator, Callable, Dict, Iterator, Optional, Union
from policy.server.models import (
    ToolUseEvent,
    PostFileEditEvent,
    PolicyDecision,
    PolicyGuidance,
)
from policy.evaluation.rego import RegoEvaluator
from policy.evaluation.parser import BashCommandParser, ParseError

from policy.guidance.python_comments import (
    comment_ratio_guidance_rule,
    comment_overlap_guidance_rule,
    commented_code_guidance_rule,
    legacy_code_guidance_rule,
)
from policy.guidance.python_imports import mid_code_import_guidance_rule
from policy.guidance.documentation import license_guidance_rule
from policy.guidance.package_management import uv_pyproject_guidance_rule

logger = logging.getLogger(__name__)

# tempa: upstream compiles one module-level evaluator from ./policies. Tempa evaluates the bundles of the
# caller's config version, so the evaluator is looked up per call; it defaults to the copied bundles.
_current_evaluator: ContextVar[Optional[RegoEvaluator]] = ContextVar("rego_evaluator", default=None)
_default_evaluator: Optional[RegoEvaluator] = None


def get_evaluator() -> RegoEvaluator:
    global _default_evaluator
    current = _current_evaluator.get()
    if current is not None:
        return current
    if _default_evaluator is None:
        _default_evaluator = RegoEvaluator()
    return _default_evaluator


def __getattr__(name: str) -> RegoEvaluator:
    # tempa: keeps upstream's module-level name working (some tests patch it).
    if name == "rego_evaluator":
        return get_evaluator()
    raise AttributeError(name)


@contextmanager
def using_evaluator(evaluator: RegoEvaluator) -> Iterator[None]:
    """Evaluate with this evaluator for the duration of the block (tempa)."""
    token = _current_evaluator.set(evaluator)
    try:
        yield
    finally:
        _current_evaluator.reset(token)

GuidanceImplementation = Callable[
    [PostFileEditEvent], Generator[PolicyGuidance, None, None]
]

GUIDANCE_REGISTRY: Dict[str, GuidanceImplementation] = {
    "comment_ratio": comment_ratio_guidance_rule,
    "comment_overlap": comment_overlap_guidance_rule,
    "commented_code": commented_code_guidance_rule,
    "legacy_code": legacy_code_guidance_rule,
    "mid_code_import": mid_code_import_guidance_rule,
    "license": license_guidance_rule,
    "uv_pyproject": uv_pyproject_guidance_rule,
}


WEBFETCH_ALLOWED_DOMAINS = [
    "aider.chat",
    "block.github.io",
    "blog.devleaps.nl",
    "code.claude.com",
    "deepwiki.com",
    "developers.googleblog.com",
    "docs.anthropic.com",
    "developers.openai.com",
    "devleaps.nl",
    "docs.docker.com",
    "docs.github.com",
    "geminicli.com",
    "github.com",
    "goose-docs.ai",
    "google-gemini.github.io",
    "huggingface.co",
    "localhost",
    "opencode.ai",
    "prismml.com",
    "pypi.org",
    "raw.githubusercontent.com",
    "www.kimi.com",
]


def evaluate_webfetch_rules(
    event: ToolUseEvent,
) -> Generator[Union[PolicyDecision, PolicyGuidance], None, None]:
    """Evaluate WebFetch rules against the event.

    Allows fetching from whitelisted documentation domains; yields nothing otherwise
    so other policies (or the default ASK) can handle the request.
    """
    if event.tool_name != "WebFetch":
        return

    url = None
    if event.parameters:
        tool_input = event.parameters.get("tool_input")
        if isinstance(tool_input, dict):
            url = tool_input.get("url", "")
        elif isinstance(tool_input, str):
            url = tool_input

    if not url:
        return

    for domain in WEBFETCH_ALLOWED_DOMAINS:
        if domain in url:
            yield PolicyDecision.allow()
            return


def evaluate_bash_rules(
    event: ToolUseEvent,
) -> Generator[Union[PolicyDecision, PolicyGuidance], None, None]:
    """Evaluate bash rules against the event using Rego policies.

    Bundles to evaluate are read from event.enabled_bundles (defaults to ['universal']).
    Yields both PolicyDecision and PolicyGuidance objects.
    """
    if not event.tool_is_bash:
        return

    # Check for quoted heredoc delimiters (not supported by bashlex)
    # tempa: tree-sitter-bash reads them, but the deny is kept (same decisions)
    # (?<!<) and (?!<) leave here-strings (<<< "text") alone
    if event.command and re.search(
        r'(?<!<)<<(?!<)-?\s*["\'][^"\']+["\']', event.command
    ):
        yield PolicyDecision.deny(
            "Quoted heredoc delimiters (<< 'EOF' or << \"EOF\") are not allowed.\n"
            "Use unquoted delimiters instead (e.g., << EOF)."
        )
        return

    try:
        command = event.command or ""
        parsed = BashCommandParser.parse(command)
        yield from get_evaluator().evaluate(
            event, parsed, bundles=event.enabled_bundles
        )

        # Also yield Rego guidances for bash commands
        guidances = get_evaluator().evaluate_guidances(
            event, parsed, bundles=event.enabled_bundles
        )
        yield from guidances
    except ParseError:
        return


def evaluate_guidance(
    event: PostFileEditEvent,
) -> Generator[Union[PolicyDecision, PolicyGuidance], None, None]:
    """Evaluate guidance checks and file-edit decisions using Rego rules.

    Bundles to evaluate are read from event.enabled_bundles (defaults to ['universal']).

    Yields both PolicyDecision objects (from file-edit `decisions` rules) and
    PolicyGuidance objects (from `guidances` rules).
    """
    # Evaluate file-edit decisions
    file_edit_decisions = get_evaluator().evaluate_file_edit_decisions(
        event, bundles=event.enabled_bundles
    )
    if file_edit_decisions:
        yield from file_edit_decisions

    # Evaluate Rego guidances for file edits (may trigger on file_path alone, no structured_patch needed)
    rego_guidances = get_evaluator().evaluate_file_edit_guidances(
        event, bundles=event.enabled_bundles
    )
    yield from rego_guidances

    if not event.structured_patch:
        return

    activated_checks = get_evaluator().evaluate_guidance_activations(
        event, bundles=event.enabled_bundles
    )

    logger.debug(f"Activated guidance checks: {activated_checks}")

    for check_name in activated_checks:
        try:
            guidance_impl = GUIDANCE_REGISTRY[check_name]
            yield from guidance_impl(event)
        except KeyError:
            logger.error(
                f"Unknown guidance check '{check_name}' - not registered in GUIDANCE_REGISTRY"
            )
        except Exception as e:
            logger.error(f"Error running guidance check '{check_name}': {e}")

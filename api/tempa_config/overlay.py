"""Config overlay: a second repo whose nodes are added to the config repo's tree (docs/config.md, "Overlay").

An installation can read an overlay next to its config repo, for nodes that must not be in the shared config,
like the demo teams that only exist on dev. The overlay only adds: files under `nodes/` that the config repo
does not have. The merged tree is validated as one config.
"""

from pathlib import Path
from shutil import copy2

from tempa_config.issues import Issue
from tempa_config.model import ConfigModel
from tempa_config.validate import load_and_validate

# Files an overlay repo may have besides nodes/; they are not merged.
IGNORED = {"README.md", "CODEOWNERS", "LICENSE"}


def apply_overlay(root: Path, overlay: Path, label: str = "overlay") -> tuple[set[str], list[Issue]]:
    """Copy the overlay's node files into `root`. Returns the added paths (relative, posix) and the issues.

    `label` prefixes the issue paths so they name the overlay repo, not the config repo. Nothing is copied
    when there is an issue.
    """
    issues: list[Issue] = []
    files: list[str] = []
    for path in sorted(p for p in overlay.rglob("*") if p.is_file()):
        rel = path.relative_to(overlay).as_posix()
        if rel.split("/")[0].startswith(".") or rel in IGNORED:
            continue
        if not rel.startswith("nodes/"):
            issues.append(Issue(f"{label}:{rel}", None, "an overlay may only add files under nodes/"))
        elif (root / rel).exists():
            issues.append(
                Issue(f"{label}:{rel}", None, "the config repo already has this file; an overlay only adds")
            )
        else:
            files.append(rel)
    if issues:
        return set(), issues
    for rel in files:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        copy2(overlay / rel, root / rel)
    return set(files), []


def relabel(issues: list[Issue], added: set[str], label: str) -> list[Issue]:
    """Point issues in files the overlay added at the overlay repo."""
    return [Issue(f"{label}:{i.file}", i.line, i.message, i.level) if i.file in added else i for i in issues]


def load_with_overlay(
    root: Path, overlay: Path, label: str = "overlay"
) -> tuple[ConfigModel | None, list[Issue], set[str]]:
    """Merge `overlay` into `root` (in place: pass a scratch copy) and validate the result as one config."""
    added, issues = apply_overlay(root, overlay, label)
    if issues:
        return None, issues, set()
    model, issues = load_and_validate(root)
    return model, relabel(issues, added, label), added

"""python -m tempa_config validate <path> [--overlay <path>]
python -m tempa_config validate-pack <path> [--forbid <word>]...
python -m tempa_config pack-archive <path>... --out <dir> [--forbid <word>]...

Exit code 0 when the config repo is valid, 1 when it has errors. Inside GitHub Actions the issues are also
printed as annotations so they show on the pull request. With `--overlay` the overlay repo's nodes are added
to the config repo first, as tempa-api does when TEMPA_CONFIG_OVERLAY_REPO is set (docs/config.md).
"""

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from tempa_config import wasm
from tempa_config.overlay import load_with_overlay
from tempa_config.pack import load_and_validate_pack, write_pack_archive
from tempa_config.validate import load_and_validate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tempa_config")
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate", help="validate a config repo")
    validate.add_argument("path", type=Path)
    validate.add_argument("--dump", action="store_true", help="print the loaded model as JSON when valid")
    validate.add_argument("--overlay", type=Path, help="an overlay repo whose nodes are added first")
    validate_pack = sub.add_parser("validate-pack", help="validate a library pack (TEMPA-117)")
    validate_pack.add_argument("path", type=Path)
    validate_pack.add_argument(
        "--forbid", action="append", default=[], help="a word the pack must not contain (repeatable)"
    )
    pack_archive = sub.add_parser(
        "pack-archive", help="validate library packs and write each as <id>-<version>.tar.gz (TEMPA-119)"
    )
    pack_archive.add_argument("paths", type=Path, nargs="+")
    pack_archive.add_argument("--out", type=Path, required=True, help="the folder to write the archives to")
    pack_archive.add_argument(
        "--forbid", action="append", default=[], help="a word the packs must not contain (repeatable)"
    )
    args = parser.parse_args(argv)

    if args.command == "validate-pack":
        return _validate_pack(args.path, args.forbid)
    if args.command == "pack-archive":
        return _pack_archives(args.paths, args.out, args.forbid)
    if args.overlay is None:
        model, issues = load_and_validate(args.path)
    else:
        with tempfile.TemporaryDirectory(prefix="tempa-config-") as tmp:
            merged = Path(tmp) / "config"
            shutil.copytree(args.path, merged, ignore=shutil.ignore_patterns(".git"))
            model, issues, _ = load_with_overlay(merged, args.overlay)
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    for issue in issues:
        print(issue.github_annotation() if in_actions else issue, file=sys.stderr)
    _note_skipped_wasm_check(in_actions)
    errors = sum(1 for i in issues if i.level == "error")
    if model is None:
        print(f"{errors} error(s); config is not valid", file=sys.stderr)
        return 1
    if args.dump:
        print(json.dumps(model.model_dump(mode="json"), indent=2))
    else:
        counts = (
            f"{len(model.nodes)} nodes, {len(model.standards)} standards, {len(model.skills)} skills, "
            f"{len(model.commands)} commands, {len(model.agents)} agents, {len(model.mcp)} mcp, "
            f"{len(model.policies)} policy bundles"
        )
        print(f"config is valid: {counts}")
    return 0


def _note_skipped_wasm_check(in_actions: bool) -> None:
    if wasm.opa_binary() is not None:
        return
    note = (
        f"WebAssembly build check skipped: no opa binary (set {wasm.OPA_PATH_ENV} or install opa "
        "1.22, see docs/config.md); tempa-api runs it when it publishes"
    )
    print(f"::notice::{note}" if in_actions else f"note: {note}", file=sys.stderr)


def _validate_pack(path: Path, forbidden: list[str]) -> int:
    pack, issues = load_and_validate_pack(path, forbidden)
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    for issue in issues:
        print(issue.github_annotation() if in_actions else issue, file=sys.stderr)
    _note_skipped_wasm_check(in_actions)
    if pack is None:
        errors = sum(1 for i in issues if i.level == "error")
        print(f"{errors} error(s); pack is not valid", file=sys.stderr)
        return 1
    counts = ", ".join(f"{len(names)} {kind}" for kind, names in pack.assets().items())
    print(f"pack {pack.manifest.id} {pack.manifest.version} is valid: {counts}")
    return 0


def _pack_archives(paths: list[Path], out: Path, forbidden: list[str]) -> int:
    """Validate every pack first and write archives only when all of them are valid."""
    packs = []
    failed = False
    for path in paths:
        pack, issues = load_and_validate_pack(path, forbidden)
        for issue in issues:
            print(f"{path}: {issue}", file=sys.stderr)
        if pack is None:
            print(f"{path}: pack is not valid", file=sys.stderr)
            failed = True
        else:
            packs.append((path, pack))
    _note_skipped_wasm_check(os.environ.get("GITHUB_ACTIONS") == "true")
    if failed:
        return 1
    for path, pack in packs:
        print(write_pack_archive(path, pack.manifest, out))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Fail on runtime dependencies whose licence the open source core cannot ship (TEMPA-313).

Reads the licence lists that CI makes (``pip-licenses --format=json`` for tempa-api, ``pnpm licenses list --json``
for the pnpm workspaces) and refuses GPL, AGPL, LGPL, SSPL, BUSL and unknown licences, unless the package is in the
allowlist with a reason. A dual licence passes when one of its choices passes (``MIT OR GPL-2.0``).

    uv run --no-project scripts/check-licences.py --allowlist scripts/licence-allowlist.toml \\
        --python python.json --pnpm pnpm.json [--pnpm more.json]
"""

import argparse
import fnmatch
import json
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

DENIED = re.compile(
    r"GPL|GNU (AFFERO |LESSER |LIBRARY )?GENERAL PUBLIC|SSPL|SERVER SIDE PUBLIC|BUSL|BUSINESS SOURCE",
    re.IGNORECASE,
)
UNKNOWN = {"", "UNKNOWN", "UNLICENSED", "NONE", "NOASSERTION", "OTHER/PROPRIETARY LICENSE"}
TOKENS = re.compile(r"(\(|\)|\s+AND\s+|\s+OR\s+|;)")


@dataclass(frozen=True)
class Package:
    ecosystem: str
    name: str
    version: str
    licence: str


@dataclass(frozen=True)
class Allowed:
    ecosystem: str
    package: str
    licence: str
    reason: str

    def covers(self, pkg: Package) -> bool:
        return (
            self.ecosystem == pkg.ecosystem
            and fnmatch.fnmatchcase(pkg.name, self.package)
            and self.licence == pkg.licence
        )


def term_ok(term: str) -> bool:
    term = term.strip()
    if term.upper() in UNKNOWN or term.upper().startswith("SEE LICENSE IN"):
        return False
    return not DENIED.search(term)


def licence_ok(expression: str) -> bool:
    """Whether a licence expression can be shipped; ``;`` (pip's list of classifiers) counts as OR."""
    tokens = [t.strip() for t in TOKENS.split(expression) if t.strip()]
    if not tokens:
        return False
    pos = 0

    def peek() -> str | None:
        return tokens[pos] if pos < len(tokens) else None

    def take() -> str:
        nonlocal pos
        pos += 1
        return tokens[pos - 1]

    def parse_or() -> bool:
        ok = parse_and()
        while peek() in ("OR", ";"):
            take()
            ok = parse_and() or ok
        return ok

    def parse_and() -> bool:
        ok = parse_atom()
        while peek() == "AND":
            take()
            ok = parse_atom() and ok
        return ok

    def parse_atom() -> bool:
        if peek() == "(":
            take()
            ok = parse_or()
            if peek() == ")":
                take()
            return ok
        return term_ok(take()) if peek() is not None else False

    ok = parse_or()
    if pos != len(tokens):
        # Free text with brackets, such as "Mozilla Public License 2.0 (MPL 2.0)": judge it as one name.
        return term_ok(expression)
    return ok


def read_python(path: Path) -> list[Package]:
    rows = json.loads(path.read_text())
    return [Package("python", r["Name"], r["Version"], r["License"]) for r in rows]


def read_pnpm(path: Path) -> list[Package]:
    by_licence = json.loads(path.read_text())
    return [
        Package("npm", p["name"], ",".join(p.get("versions", [])), licence)
        for licence, packages in by_licence.items()
        for p in packages
    ]


def read_allowlist(path: Path) -> list[Allowed]:
    entries = tomllib.loads(path.read_text()).get("allow", [])
    return [Allowed(e["ecosystem"], e["package"], e["licence"], e["reason"]) for e in entries]


def check(packages: list[Package], allowlist: list[Allowed]) -> tuple[list[Package], list[tuple[Package, Allowed]]]:
    """The refused packages, and the allowed ones with the entry that allows them."""
    refused: list[Package] = []
    allowed: list[tuple[Package, Allowed]] = []
    for pkg in sorted(set(packages), key=lambda p: (p.ecosystem, p.name.lower())):
        if licence_ok(pkg.licence):
            continue
        entry = next((a for a in allowlist if a.covers(pkg)), None)
        if entry is None:
            refused.append(pkg)
        else:
            allowed.append((pkg, entry))
    return refused, allowed


def self_test() -> None:
    for good in [
        "MIT",
        "Apache-2.0 OR BSD-3-Clause",
        "Apache Software License; MIT License",
        "MIT OR GPL-2.0",
        "(MIT OR GPL-3.0) AND BSD-3-Clause",
        "MPL-2.0",
        "CC-BY-4.0",
        "BSL-1.0",
        "Mozilla Public License 2.0 (MPL 2.0)",
    ]:
        assert licence_ok(good), good
    for bad in [
        "GPL-3.0-or-later",
        "LGPL-3.0-only",
        "AGPL-3.0",
        "SSPL-1.0",
        "BUSL-1.1",
        "UNKNOWN",
        "",
        "MIT AND GPL-2.0",
        "(MIT OR Apache-2.0) AND LGPL-2.1",
        "GNU General Public License v3 (GPLv3)",
        "SEE LICENSE IN LICENSE.md",
        "UNLICENSED",
        "GNU Lesser General Public License v3 (LGPLv3)",
    ]:
        assert not licence_ok(bad), bad
    entry = Allowed("npm", "@img/sharp-libvips-*", "LGPL-3.0-or-later", "test")
    assert entry.covers(Package("npm", "@img/sharp-libvips-linux-x64", "1", "LGPL-3.0-or-later"))
    assert not entry.covers(Package("npm", "@img/sharp-libvips-linux-x64", "1", "GPL-3.0"))
    assert not entry.covers(Package("python", "@img/sharp-libvips-linux-x64", "1", "LGPL-3.0-or-later"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--allowlist", type=Path, required=True)
    parser.add_argument("--python", type=Path, action="append", default=[])
    parser.add_argument("--pnpm", type=Path, action="append", default=[])
    args = parser.parse_args()

    self_test()
    packages = [p for f in args.python for p in read_python(f)] + [p for f in args.pnpm for p in read_pnpm(f)]
    allowlist = read_allowlist(args.allowlist)
    refused, allowed = check(packages, allowlist)

    print(f"Scanned {len(set(packages))} runtime packages.")
    for pkg, entry in allowed:
        print(f"allowed  {pkg.ecosystem}  {pkg.name} {pkg.version}  {pkg.licence}  ({entry.reason})")
    used = {entry for _, entry in allowed}
    for entry in allowlist:
        if entry not in used:
            print(
                f"::warning::Allowlist entry {entry.ecosystem} {entry.package} ({entry.licence}) matches nothing; remove it."
            )
    for pkg in refused:
        print(
            f"::error::{pkg.ecosystem} {pkg.name} {pkg.version} has licence '{pkg.licence}', which the core cannot ship."
        )
    if refused:
        print(f"\n{len(refused)} package(s) refused. Replace them, or add them to {args.allowlist} with a reason.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

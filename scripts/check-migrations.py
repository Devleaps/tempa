"""Flag destructive operations in new Alembic migrations (TEMPA-340, expand and contract in docs/releases.md).

A migration's ``upgrade()`` may not drop or rename a column or table unless the operation carries a comment
``# contract: safe because <reason>`` on its own line or on the comment lines right above it. The reason says why no
release that is still running (the previous release during a rolling upgrade, or an LTS line upgrading) reads the
column or table any more: the code stopped using it in an earlier release. ``downgrade()`` is not checked.

Flagged: ``op.drop_column``, ``op.drop_table``, ``op.rename_table``, ``op.alter_column(..., new_column_name=...)``
(also on a ``batch_alter_table`` object), and ``op.execute`` with SQL that drops or renames a column or table.

    uv run --no-project scripts/check-migrations.py api/migrations/versions/0066_x.py [...]
    uv run --no-project scripts/check-migrations.py --base origin/main     (the migrations added since the base)
"""

import argparse
import ast
import io
import re
import subprocess
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

MIGRATIONS = "api/migrations/versions"
MARKER = re.compile(r"#\s*contract:\s*safe because\s+\S", re.IGNORECASE)
DESTRUCTIVE_SQL = re.compile(
    r"\bDROP\s+(COLUMN|TABLE)\b|\bRENAME\s+(COLUMN\b|TO\b)",
    re.IGNORECASE,
)
DROPS = {"drop_column", "drop_table", "rename_table"}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    what: str

    def __str__(self) -> str:
        return (
            f"{self.path}:{self.line}: {self.what} in upgrade() without '# contract: safe because <reason>' "
            "(expand and contract: docs/releases.md)"
        )


def _sql_of(node: ast.expr) -> str | None:
    """The SQL text of op.execute's argument: a string, or sa.text("...")."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
    if isinstance(node, ast.Call) and node.args:
        return _sql_of(node.args[0])
    if isinstance(node, ast.BinOp):
        left, right = _sql_of(node.left), _sql_of(node.right)
        return (left or "") + (right or "")
    return None


def _destructive(call: ast.Call) -> str | None:
    func = call.func
    if not isinstance(func, ast.Attribute):
        return None
    name = func.attr
    if name in DROPS:
        return name
    if name == "alter_column" and any(k.arg == "new_column_name" for k in call.keywords):
        return "alter_column(new_column_name=...)"
    if name == "execute" and call.args:
        sql = _sql_of(call.args[0])
        if sql and (match := DESTRUCTIVE_SQL.search(sql)):
            return f"execute({' '.join(match.group(0).split()).upper()} ...)"
    return None


def _comments(source: str) -> dict[int, str]:
    found: dict[int, str] = {}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            found[token.start[0]] = token.string
    return found


def _marked(call: ast.Call, lines: list[str], comments: dict[int, str]) -> bool:
    end = call.end_lineno or call.lineno
    if any(MARKER.search(comments.get(n, "")) for n in range(call.lineno, end + 1)):
        return True
    n = call.lineno - 1
    while n >= 1 and lines[n - 1].strip().startswith("#"):
        if MARKER.search(lines[n - 1]):
            return True
        n -= 1
    return False


def check_source(source: str, path: str) -> list[Finding]:
    tree = ast.parse(source, filename=path)
    lines = source.splitlines()
    comments = _comments(source)
    findings: list[Finding] = []
    for func in tree.body:
        if not (isinstance(func, ast.FunctionDef) and func.name == "upgrade"):
            continue
        for node in ast.walk(func):
            if isinstance(node, ast.Call) and (what := _destructive(node)) and not _marked(node, lines, comments):
                findings.append(Finding(path, node.lineno, what))
    return findings


def added_since(base: str) -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=A", f"{base}...HEAD", "--", MIGRATIONS],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line for line in out.splitlines() if line.endswith(".py")]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("files", nargs="*", help="migration files to check")
    parser.add_argument("--base", help="check the migrations added since this git ref instead")
    args = parser.parse_args(argv)
    files = added_since(args.base) if args.base else args.files
    findings = [f for path in files for f in check_source(Path(path).read_text(encoding="utf-8"), path)]
    for finding in findings:
        print(finding)
    print(f"checked {len(files)} migration(s): {len(findings)} destructive operation(s) without a contract marker")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())

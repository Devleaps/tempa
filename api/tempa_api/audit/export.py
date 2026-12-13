"""The audit log as a file a tenant takes away (TEMPA-133), and the check of such a file without Tempa.

Every exported row carries the fields its hash covers (`audit.CHAINED_FIELDS`), its `prev_hash` and its
`hash`, so `sha256(prev_hash + canonical(fields)) == hash` can be recomputed by anyone. Consecutive rows of an
unfiltered export also link (`prev_hash` is the previous row's `hash`), back to the genesis (64 zeros) in the
first page. `tempa audit verify` (client/src/audit/verify.ts) does the same as `check` here; both are tested
on one fixture so they cannot drift.

Formats: JSONL (one JSON object per line), CSV (a header row; `details` as its canonical JSON, an empty cell
is null) and JSON (for the MCP tool). Pure: no database, no I/O.
"""

import csv
import io
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from tempa_api.audit import CHAINED_FIELDS, GENESIS, chained_fields, digest_fields
from tempa_api.db.models import AuditLog

FIELDS = ("id", *CHAINED_FIELDS, "prev_hash", "hash")
"""The columns of an export, in order."""
FORMATS = ("jsonl", "csv", "json")
MEDIA_TYPES = {"jsonl": "application/x-ndjson", "csv": "text/csv", "json": "application/json"}
_NULLABLE = ("target", "node_path")


def export_row(row: AuditLog) -> dict[str, Any]:
    return {"id": row.id, **chained_fields(row), "prev_hash": row.prev_hash, "hash": row.hash}


def to_jsonl(rows: Iterable[Mapping[str, Any]]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows)


def to_csv(rows: Iterable[Mapping[str, Any]], *, header: bool = True) -> str:
    """The rows as CSV; without the header row for the next part of a streamed file."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    if header:
        writer.writerow(FIELDS)
    for r in rows:
        cells = {
            **r,
            "details": json.dumps(r["details"], sort_keys=True, separators=(",", ":"), ensure_ascii=False),
        }
        writer.writerow(["" if cells[f] is None else cells[f] for f in FIELDS])
    return out.getvalue()


class ExportFormatError(ValueError):
    """A file that is not an audit export: the message says which line."""


def parse(text: str) -> list[dict[str, Any]]:
    """The rows of a JSONL or CSV export (told apart by the first line)."""
    first = text.lstrip().split("\n", 1)[0]
    if first.startswith("{"):
        rows = []
        for number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except ValueError:
                raise ExportFormatError(f"line {number} is not JSON") from None
            if not isinstance(value, dict):
                raise ExportFormatError(f"line {number} is not a JSON object")
            rows.append(value)
        return rows
    reader = csv.DictReader(io.StringIO(text))
    if tuple(reader.fieldnames or ()) != FIELDS:
        raise ExportFormatError(f"the CSV header is not {','.join(FIELDS)}")
    return [_csv_row(r, n) for n, r in enumerate(reader, 2)]


def _csv_row(cells: Mapping[str, str], number: int) -> dict[str, Any]:
    try:
        details = json.loads(cells["details"])
        row_id = int(cells["id"])
    except ValueError:
        raise ExportFormatError(f"line {number}: id or details is not valid") from None
    row: dict[str, Any] = {**cells, "id": row_id, "details": details}
    for name in _NULLABLE:
        if row[name] == "":
            row[name] = None
    return row


@dataclass
class Check:
    ok: bool
    rows: int = 0
    links: int = 0
    """Consecutive rows whose `prev_hash` is the previous row's `hash`."""
    gaps: list[int] = field(default_factory=list)
    """Rows that do not link to the row before them in the file (a filtered export, or a missing row)."""
    from_genesis: bool = False
    """The first row starts the tenant's chain."""
    broken_at: int | None = None
    reason: str | None = None


def _fail(check: Check, row_id: Any, reason: str) -> Check:
    check.ok, check.broken_at, check.reason = False, row_id if isinstance(row_id, int) else None, reason
    return check


def check(rows: Sequence[Mapping[str, Any]], *, strict: bool = False, head: str | None = None) -> Check:
    """Check an export's rows: each row's hash, and the links between them. `strict`: also a complete chain
    from the genesis (an unfiltered export of every page). `head`: the last row must be this hash (the chain
    head the export answered with), so nothing after it was left out."""
    result = Check(ok=True)
    tenants: set[Any] = set()
    previous: Mapping[str, Any] | None = None
    for row in rows:
        missing = [f for f in FIELDS if f not in row]
        if missing:
            return _fail(result, row.get("id"), f"a row without {', '.join(missing)}")
        tenants.add(row["tenant_id"])
        if len(tenants) > 1:
            return _fail(result, row["id"], "rows of more than one tenant")
        if digest_fields(str(row["prev_hash"]), dict(row)) != row["hash"]:
            return _fail(result, row["id"], "row content does not match its hash")
        if previous is None:
            result.from_genesis = row["prev_hash"] == GENESIS
        elif row["prev_hash"] == previous["hash"]:
            result.links += 1
        elif row["id"] <= previous["id"]:
            return _fail(result, row["id"], "rows are out of order")
        else:
            result.gaps.append(row["id"])
        previous = row
        result.rows += 1
    if strict and not result.from_genesis:
        return _fail(result, rows[0]["id"] if rows else None, "the export does not start at the genesis")
    if strict and result.gaps:
        return _fail(result, result.gaps[0], "prev_hash does not match the previous row")
    if head is not None and (previous is None or previous["hash"] != head):
        return _fail(result, previous["id"] if previous else None, "the last row is not the chain head")
    return result

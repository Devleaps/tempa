"use client";

/**
 * A dashboard table (TEMPA-274): sortable by every column, team names linking to the node, Fleet and Work
 * board, counts linking to the work behind them, and a CSV of exactly the rows shown, in the order shown.
 * The rows come in as plain data from `lib/dashboard`, which picks the team-grain columns.
 */
import { ArrowDown, ArrowUp, Download } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { formatNumber } from "@/lib/format";
import type { KpiTable, TableCell, TableColumn, TableSort } from "@/lib/dashboard";
import { nextSort, sortRows, tableCsv } from "@/lib/dashboard";
import { Meter, SeriesSwatch } from "./charts";
import { Badge, Mono, TableFrame, cn, secondaryButtonClass, td, th } from "./ui";

const small = `${secondaryButtonClass} h-8 px-3 text-xs`;
const link = "hover:underline underline-offset-2";

function SortHeader({
  column,
  sort,
  onSort,
}: {
  column: TableColumn;
  sort: TableSort;
  onSort: (column: TableColumn) => void;
}) {
  const active = sort.key === column.key;
  const Arrow = sort.dir === "asc" ? ArrowUp : ArrowDown;
  const numeric = column.kind === "number" || column.kind === "delta";
  return (
    <th
      className={cn(th, numeric && "text-right")}
      aria-sort={active ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}
    >
      <button
        type="button"
        className="inline-flex items-center gap-1 rounded hover:text-fg focus-visible:outline-2"
        onClick={() => onSort(column)}
        title={column.title}
      >
        {column.slot ? <SeriesSwatch slot={column.slot} /> : null}
        {column.label}
        {active ? <Arrow className="size-3" aria-hidden /> : null}
      </button>
    </th>
  );
}

function shown(cell: TableCell): string {
  if (cell.text !== undefined) return cell.text;
  if (typeof cell.value === "number") return formatNumber(cell.value);
  return cell.value ?? "—";
}

function Cell({ column, cell, label }: { column: TableColumn; cell: TableCell | undefined; label: string }) {
  if (!cell) return <td className={td} />;
  switch (column.kind) {
    case "team":
      return (
        <td className={td}>
          {cell.href ? (
            <Link href={cell.href} className={cn("font-mono text-[12.5px]", link)}>
              {shown(cell)}
            </Link>
          ) : (
            <Mono>{shown(cell)}</Mono>
          )}
          {cell.links?.length ? (
            <span className="mt-0.5 flex gap-2 text-xs text-fg-muted">
              {cell.links.map((l) => (
                <Link key={l.label} href={l.href} className={link}>
                  {l.label}
                </Link>
              ))}
            </span>
          ) : null}
        </td>
      );
    case "mono":
      return (
        <td className={`${td} break-all`}>
          <Mono>{shown(cell)}</Mono>
        </td>
      );
    case "badge":
      return (
        <td className={td}>
          <Badge>{shown(cell)}</Badge>
        </td>
      );
    case "rate":
      return (
        <td className={td}>
          <Meter rate={typeof cell.value === "number" ? cell.value : null} label={label} />
        </td>
      );
    case "number":
    case "delta":
      return (
        <td
          className={cn(
            `${td} tempa-num whitespace-nowrap text-right`,
            column.kind === "delta" && cell.value === null && "text-fg-muted",
          )}
        >
          {cell.href ? (
            <Link href={cell.href} className={link} title="Open the work where this happened">
              {shown(cell)}
            </Link>
          ) : (
            shown(cell)
          )}
        </td>
      );
    default:
      return <td className={td}>{shown(cell)}</td>;
  }
}

function download(name: string, text: string): void {
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

/** The table, its sort in the header buttons, and the CSV button above it. `suffix` names the CSV's period. */
export function KpiTableView({ table, suffix }: { table: KpiTable; suffix: string }) {
  const [sort, setSort] = useState<TableSort>(table.sort);
  const rows = sortRows(table, sort);
  return (
    <div>
      <div className="mb-2 flex justify-end">
        <button
          type="button"
          className={small}
          onClick={() => download(`${table.filename}-${suffix}.csv`, tableCsv(table.columns, rows))}
        >
          <Download className="size-3.5" aria-hidden strokeWidth={1.75} />
          CSV
          <span className="sr-only"> of {table.label.toLowerCase()}</span>
        </button>
      </div>
      <TableFrame label={table.label}>
        <thead>
          <tr>
            {table.columns.map((c) => (
              <SortHeader key={c.key} column={c} sort={sort} onSort={(col) => setSort(nextSort(sort, col))} />
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              {table.columns.map((c) => (
                <Cell key={c.key} column={c} cell={r.cells[c.key]} label={`${r.id} ${c.label}`} />
              ))}
            </tr>
          ))}
        </tbody>
      </TableFrame>
    </div>
  );
}

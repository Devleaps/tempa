"use client";

import { Check, ChevronsUpDown, X } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState, type FocusEvent, type KeyboardEvent } from "react";
import type { NodeKindName } from "@/lib/api-types";
import {
  filterRows,
  firstMatch,
  pickerKey,
  pickerRows,
  type PickerNode,
  type PickerRow,
} from "@/lib/node-picker";
import { KindIcon } from "./tree-tables";
import { Mono, cn, inputClass } from "./ui";

export type { PickerNode } from "@/lib/node-picker";

interface CommonProps {
  /** The nodes to choose from, in any order: the picker sorts them into the tree. */
  nodes: readonly PickerNode[];
  /** The id of the text field, for a `<label htmlFor>`. */
  id?: string;
  /** An accessible name when there is no visible label. */
  label?: string;
  /** Only this node and the nodes below it. */
  scope?: string;
  /** A form field name: the choice is posted as hidden inputs (one per node when multiple). */
  name?: string;
  /** A first choice outside the tree, such as "All of my scope" (value "" unless given). Single choice only. */
  emptyOption?: { label: string; value?: string };
  /** Shown in the field while nothing is chosen. */
  placeholder?: string;
  disabled?: boolean;
  /** Start with the list open (tests and pages that pick at once). */
  defaultOpen?: boolean;
  className?: string;
}

interface SingleProps extends CommonProps {
  multiple?: false;
  /** Controlled value (a node id, or the empty option's value). */
  value?: string;
  /** Uncontrolled start value, for a plain form with `name`. */
  defaultValue?: string;
  onChange?: (id: string) => void;
}

interface MultipleProps extends CommonProps {
  multiple: true;
  value?: readonly string[];
  defaultValue?: readonly string[];
  onChange?: (ids: string[]) => void;
}

export type NodePickerProps = SingleProps | MultipleProps;

interface Item {
  value: string;
  label: string;
  row: PickerRow | null;
}

/**
 * The one way to choose a node in tempa-web (TEMPA-269): an editable combobox over a listbox that shows
 * the tree (indented per level, with the kind's icon, the name and the id). Typing filters by name or id and
 * keeps a match's ancestors; the arrows, Home, End, Enter, Escape and Tab work as in any combobox.
 *
 * - Single choice: `value` + `onChange(id)`, or `name` + `defaultValue` inside a plain GET form.
 * - Multiple choice: `multiple`, `value: string[]` + `onChange(ids)`; the list stays open while choosing and
 *   the chosen nodes show as chips under the field.
 * - `nodes` take `{ id, name, kind, path, parent? }` (the live tree or a draft's tree); `scope` narrows the
 *   list to one node and its subtree; `emptyOption` adds a choice outside the tree ("All of my scope").
 */
export function NodePicker(props: NodePickerProps) {
  const { nodes, scope, name, emptyOption, placeholder, disabled = false, className } = props;
  const rows = useMemo(() => pickerRows(nodes, scope), [nodes, scope]);
  const [ownSingle, setOwnSingle] = useState(props.multiple ? "" : (props.defaultValue ?? ""));
  const [ownMultiple, setOwnMultiple] = useState<readonly string[]>(
    props.multiple ? (props.defaultValue ?? []) : [],
  );
  const single = props.multiple ? "" : (props.value ?? ownSingle);
  const chosen: readonly string[] = props.multiple ? (props.value ?? ownMultiple) : [single];
  const [open, setOpen] = useState(props.defaultOpen ?? false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(-1);
  const field = useRef<HTMLInputElement>(null);
  const base = useId();
  const listId = `${base}-list`;
  const optionId = (i: number) => `${base}-option-${i}`;

  const items = useMemo<Item[]>(() => {
    const tree = filterRows(rows, query).map((row) => ({ value: row.node.id, label: row.node.name, row }));
    const empty =
      emptyOption && !props.multiple && !query.trim()
        ? [{ value: emptyOption.value ?? "", label: emptyOption.label, row: null }]
        : [];
    return [...empty, ...tree];
  }, [rows, query, emptyOption, props.multiple]);

  useEffect(() => {
    if (open && active >= 0) document.getElementById(optionId(active))?.scrollIntoView({ block: "nearest" });
  }, [open, active]);

  const labelOf = (value: string): string => {
    if (emptyOption && !props.multiple && value === (emptyOption.value ?? "")) return emptyOption.label;
    return rows.find((r) => r.node.id === value)?.node.name ?? value;
  };
  const shown = props.multiple ? "" : single || emptyOption ? labelOf(single) : "";

  function show(at?: number): void {
    const current = items.findIndex((item) => chosen.includes(item.value));
    setActive(at ?? Math.max(current, 0));
    setOpen(true);
  }

  function close(): void {
    setOpen(false);
    setQuery("");
    setActive(-1);
  }

  function choose(item: Item): void {
    if (props.multiple) {
      const next = chosen.includes(item.value)
        ? chosen.filter((v) => v !== item.value)
        : [...chosen, item.value];
      if (props.value === undefined) setOwnMultiple(next);
      props.onChange?.(next);
      return;
    }
    if (props.value === undefined) setOwnSingle(item.value);
    props.onChange?.(item.value);
    close();
  }

  function unselect(value: string): void {
    if (!props.multiple) return;
    const next = chosen.filter((v) => v !== value);
    if (props.value === undefined) setOwnMultiple(next);
    props.onChange?.(next);
    field.current?.focus();
  }

  function onKey(event: KeyboardEvent<HTMLInputElement>): void {
    const action = pickerKey(event.key, open, active, items.length);
    if (!action) return;
    if ("close" in action) {
      if (event.key === "Escape") {
        // Escape closes the list, not the dialog around the picker.
        event.preventDefault();
        event.stopPropagation();
      }
      close();
      return;
    }
    event.preventDefault();
    if ("open" in action) show(action.move);
    else if ("move" in action) setActive(action.move);
    else if (items[active]) choose(items[active]);
  }

  function onBlur(event: FocusEvent<HTMLDivElement>): void {
    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) close();
  }

  return (
    <div className={cn("relative", className)} onBlur={onBlur}>
      {name ? chosen.map((v) => <input key={v || "empty"} type="hidden" name={name} value={v} />) : null}
      <div className="relative">
        <input
          ref={field}
          id={props.id}
          type="text"
          role="combobox"
          aria-label={props.label}
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={open && active >= 0 && items[active] ? optionId(active) : undefined}
          autoComplete="off"
          spellCheck={false}
          disabled={disabled}
          value={open ? query : shown}
          placeholder={open ? shown || "Type to filter" : placeholder}
          onChange={(e) => {
            setQuery(e.target.value);
            // The empty option leaves the list once there is text, so the rows start at 0.
            setActive(firstMatch(filterRows(rows, e.target.value), e.target.value));
            setOpen(true);
          }}
          onClick={() => (open ? undefined : show())}
          onKeyDown={onKey}
          className={cn(inputClass, "pr-8")}
        />
        <ChevronsUpDown
          className="pointer-events-none absolute top-1/2 right-2.5 size-3.5 -translate-y-1/2 text-fg-muted"
          aria-hidden
          strokeWidth={1.5}
        />
      </div>
      {open ? (
        <ul
          id={listId}
          role="listbox"
          aria-label={props.label ?? "Nodes"}
          aria-multiselectable={props.multiple ? true : undefined}
          className="absolute z-30 mt-1 max-h-64 w-full overflow-y-auto rounded-md border border-line bg-bg-elev p-1 shadow-lg"
        >
          {items.map((item, i) => {
            const selected = chosen.includes(item.value);
            return (
              <li
                key={item.row ? item.value : `empty-${item.value}`}
                id={optionId(i)}
                role="option"
                aria-selected={selected}
                title={item.row ? pathText(item.row.node) : undefined}
                // Keep the focus in the field: a pointer choice must not blur (and close) the picker first.
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => choose(item)}
                onPointerMove={() => setActive(i)}
                style={{ paddingLeft: `${0.5 + (item.row?.depth ?? 0) * 1.25}rem` }}
                className={cn(
                  "flex min-h-8 cursor-pointer items-center gap-2 rounded py-1 pr-2 text-sm",
                  i === active ? "bg-bg-inset text-fg" : "text-fg-muted",
                )}
              >
                {item.row ? <KindIcon kind={item.row.node.kind as NodeKindName} /> : null}
                <span className={cn("truncate", selected && "font-medium text-fg")}>{item.label}</span>
                {item.row ? <Mono className="truncate text-fg-subtle">{item.value}</Mono> : null}
                {selected ? (
                  <Check className="ml-auto size-4 shrink-0 text-accent" aria-hidden strokeWidth={1.5} />
                ) : null}
              </li>
            );
          })}
          {items.length ? null : (
            <li role="presentation" className="px-2 py-1.5 text-sm text-fg-muted">
              {rows.length ? "No node matches." : "No nodes to choose from."}
            </li>
          )}
        </ul>
      ) : null}
      {props.multiple && chosen.length ? (
        <ul className="mt-2 flex flex-wrap gap-1" aria-label="Chosen nodes">
          {chosen.map((v) => (
            <li key={v}>
              <button
                type="button"
                disabled={disabled}
                onClick={() => unselect(v)}
                aria-label={`Unselect ${labelOf(v)}`}
                className="inline-flex items-center gap-1 rounded-full border border-line px-2 py-0.5 text-xs hover:bg-bg-inset"
              >
                {labelOf(v)}
                <X className="size-3" aria-hidden />
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function pathText(node: PickerNode): string {
  return typeof node.path === "string" ? node.path.split(".").join(" › ") : node.path.join(" › ");
}

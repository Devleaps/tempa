"use client";

import { Check, ChevronsUpDown, Monitor, Moon, Sun } from "lucide-react";
import type { KeyboardEvent } from "react";
import { useEffect, useId, useRef, useState } from "react";
import type { Mode, Theme } from "@/lib/theme";
import {
  CONSOLE_SHELL_ID,
  MODES,
  MODE_LABELS,
  THEMES,
  THEME_LABELS,
  THEME_SWATCH,
  modeCookie,
  themeCookie,
} from "@/lib/theme";
import { cn } from "./ui";

/** What the picker needs from the page: the cookie jar and the shell that carries data-theme. */
export interface ThemeTarget {
  cookie: string;
  getElementById(id: string): { dataset: DOMStringMap } | null;
}

/** Store the choice for a year and repaint the console at once (no reload). */
export function applyTheme(theme: Theme, target: ThemeTarget): void {
  target.cookie = themeCookie(theme);
  const shell = target.getElementById(CONSOLE_SHELL_ID);
  if (shell) shell.dataset.theme = theme;
}

/** Store the appearance for a year and repaint the console at once; the page follows the shell in CSS. */
export function applyMode(mode: Mode, target: ThemeTarget): void {
  target.cookie = modeCookie(mode);
  const shell = target.getElementById(CONSOLE_SHELL_ID);
  if (shell) shell.dataset.mode = mode;
}

const MODE_ICONS: Record<Mode, typeof Sun> = { dark: Moon, light: Sun, system: Monitor };

/**
 * Dark, light or the system's appearance, under the theme picker: three small toggle buttons, the current one
 * pressed. It works with every colour theme.
 */
export function ModeSwitch({ value, onChange }: { value: Mode; onChange: (mode: Mode) => void }) {
  return (
    <div role="group" aria-label="Appearance" className="flex gap-1 rounded-md bg-bg-inset p-1">
      {MODES.map((mode) => {
        const Icon = MODE_ICONS[mode];
        const pressed = mode === value;
        return (
          <button
            key={mode}
            type="button"
            aria-pressed={pressed}
            title={`${MODE_LABELS[mode]} appearance`}
            onClick={() => {
              applyMode(mode, document);
              onChange(mode);
            }}
            className={cn(
              "flex min-h-8 flex-1 items-center justify-center rounded px-2 transition-colors",
              pressed ? "bg-bg-elev text-fg ring-1 ring-line" : "text-fg-muted hover:text-fg",
            )}
          >
            <Icon className="size-4 shrink-0" aria-hidden strokeWidth={1.5} />
            {/* Icons only: three words do not fit the side menu's width; the title shows the name on hover. */}
            <span className="sr-only">{MODE_LABELS[mode]}</span>
          </button>
        );
      })}
    </div>
  );
}

export type ListKeyAction = { move: number } | { choose: true } | { close: true } | null;

/**
 * What a key does in the open list: arrows move (wrapping), Home and End jump, Enter and Space choose,
 * Escape and Tab close. Anything else is left to the browser.
 */
export function listKey(key: string, active: number, count: number): ListKeyAction {
  switch (key) {
    case "ArrowDown":
      return { move: (active + 1) % count };
    case "ArrowUp":
      return { move: (active - 1 + count) % count };
    case "Home":
      return { move: 0 };
    case "End":
      return { move: count - 1 };
    case "Enter":
    case " ":
      return { choose: true };
    case "Escape":
    case "Tab":
      return { close: true };
    default:
      return null;
  }
}

function Swatch({ theme }: { theme: Theme }) {
  // The swatch shows another theme's accent, which no token of the current theme carries.
  return (
    <span
      aria-hidden
      className="size-2.5 shrink-0 rounded-full"
      style={{ background: THEME_SWATCH[theme] }}
    />
  );
}

/**
 * The console's theme picker, at the foot of the side menu: a small button with the current theme that
 * opens a list of the three (Forge orange, Temper blue, Devleaps red). The list opens in place, above the
 * button, so it never covers the navigation. The choice is stored per browser and applies at once.
 */
export function ThemePicker({
  value: theme,
  onChange,
  defaultOpen = false,
}: {
  value: Theme;
  onChange: (theme: Theme) => void;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const [active, setActive] = useState(THEMES.indexOf(theme));
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const root = useRef<HTMLDivElement>(null);
  const id = useId();
  const listId = `${id}-themes`;

  useEffect(() => {
    if (!open) return;
    list.current?.focus();
    const onPointer = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onPointer);
    return () => document.removeEventListener("pointerdown", onPointer);
  }, [open]);

  function show(): void {
    setActive(THEMES.indexOf(theme));
    setOpen(true);
  }

  function close(returnFocus: boolean): void {
    setOpen(false);
    if (returnFocus) button.current?.focus();
  }

  function choose(next: Theme): void {
    applyTheme(next, document);
    onChange(next);
    close(true);
  }

  function onButtonKey(event: KeyboardEvent<HTMLButtonElement>): void {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    show();
  }

  function onListKey(event: KeyboardEvent<HTMLUListElement>): void {
    const action = listKey(event.key, active, THEMES.length);
    if (!action) return;
    if ("close" in action) {
      // Escape closes only the list, not the phone drawer around it; Tab moves on as usual.
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
      }
      close(event.key === "Escape");
      return;
    }
    event.preventDefault();
    if ("move" in action) setActive(action.move);
    else choose(THEMES[active]!);
  }

  return (
    <div ref={root} className="flex flex-col gap-1">
      {open ? (
        <ul
          ref={list}
          id={listId}
          role="listbox"
          aria-label="Theme"
          tabIndex={-1}
          aria-activedescendant={`${id}-${THEMES[active]}`}
          onKeyDown={onListKey}
          className="flex flex-col gap-0.5 rounded-md border border-line bg-bg p-1"
        >
          {THEMES.map((option, i) => {
            const selected = option === theme;
            return (
              <li
                key={option}
                id={`${id}-${option}`}
                role="option"
                aria-selected={selected}
                onClick={() => choose(option)}
                onPointerMove={() => setActive(i)}
                className={cn(
                  "flex min-h-9 cursor-pointer items-center gap-2.5 rounded px-2.5 text-sm",
                  i === active ? "bg-bg-inset text-fg" : "text-fg-muted",
                )}
              >
                <Swatch theme={option} />
                <span className="flex-1">{THEME_LABELS[option]}</span>
                {selected ? <Check className="size-4 text-accent" aria-hidden strokeWidth={1.5} /> : null}
              </li>
            );
          })}
        </ul>
      ) : null}
      <button
        ref={button}
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        onClick={() => (open ? close(false) : show())}
        onKeyDown={onButtonKey}
        title="Change the theme"
        className="flex min-h-9 w-full items-center gap-2.5 rounded-md px-3 text-sm text-fg-muted transition-colors hover:bg-bg-inset hover:text-fg"
      >
        <Swatch theme={theme} />
        <span className="flex-1 truncate text-left">
          <span className="sr-only">Theme: </span>
          {THEME_LABELS[theme]}
        </span>
        <ChevronsUpDown className="size-3.5 shrink-0" aria-hidden strokeWidth={1.5} />
      </button>
    </div>
  );
}

import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { THEMES } from "@/lib/theme";

/**
 * The console's light mode lives in globals.css twice: under data-mode="light" and, inside a
 * prefers-color-scheme media query, under data-mode="system". These read the stylesheet and keep the two in
 * step, make sure light mode decides every colour a theme sets, and check its text colours' contrast.
 */
const CSS = readFileSync(path.join(import.meta.dirname, "..", "src", "app", "globals.css"), "utf8");

/** The declarations of the first rule whose selector starts with `selector`, as a name → value map. */
function block(selector: string, from = 0): Map<string, string> {
  const start = CSS.indexOf(selector, from);
  if (start < 0) throw new Error(`no rule for ${selector}`);
  const open = CSS.indexOf("{", start);
  const body = CSS.slice(open + 1, CSS.indexOf("}", open));
  const pairs = body
    .split(";")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => [line.slice(0, line.indexOf(":")).trim(), line.slice(line.indexOf(":") + 1).trim()]);
  return new Map(pairs as [string, string][]);
}

/** The light-mode rules: from the first data-mode="light" rule up to the system media query. */
function lightRules(): string {
  const start = CSS.indexOf('[data-mode="light"],');
  return CSS.slice(start, CSS.indexOf("@media (prefers-color-scheme: light)", start));
}

/** The system-mode rules inside the media query, written as if they were the light ones. */
function systemRules(): string {
  const media = CSS.indexOf("@media (prefers-color-scheme: light)");
  const start = CSS.indexOf('[data-mode="system"]', media);
  const end = CSS.lastIndexOf("}", CSS.indexOf("@theme inline", media));
  return CSS.slice(start, end).replaceAll('data-mode="system"', 'data-mode="light"');
}

const squash = (text: string): string => text.replace(/\s+/g, " ").trim();

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = Number.parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi! + 0.05) / (lo! + 0.05);
}

describe("the console's light mode", () => {
  const light = block('[data-mode="light"],');

  it("is the same whether picked or followed from the operating system", () => {
    expect(squash(systemRules())).toBe(squash(lightRules()));
  });

  it("decides every colour a dark theme sets, apart from the plate (already light)", () => {
    for (const theme of THEMES) {
      const dark = block(`[data-theme="${theme}"]`);
      const missing = [...dark.keys()].filter((name) => !name.startsWith("--plate") && !light.has(name));
      expect(missing, theme).toEqual([]);
    }
  });

  it("keeps every text colour at 4.5:1 or more on the page and on cards", () => {
    const grounds = ["--bg", "--surface"].map((name) => light.get(name)!);
    const texts = ["--ink", "--ink-muted", "--ink-subtle", "--ink-faint", "--ok", "--accent-2"];
    const verdicts = [
      "--verdict-deny",
      "--verdict-ask",
      "--verdict-guidance",
      "--verdict-allow",
      "--verdict-defer",
    ];
    for (const name of [...texts, ...verdicts]) {
      for (const ground of grounds)
        expect(contrast(light.get(name)!, ground), name).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("uses each theme's plate accent ink as the accent, which carries white text and reads as text", () => {
    expect(light.get("--accent")).toBe("var(--plate-accent-ink)");
    expect(light.get("--on-accent")).toBe("#ffffff");
    for (const theme of THEMES) {
      const ink = block(`[data-theme="${theme}"]`).get("--plate-accent-ink")!;
      expect(contrast(ink, "#ffffff"), theme).toBeGreaterThanOrEqual(4.5);
      expect(contrast(ink, light.get("--bg")!), theme).toBeGreaterThanOrEqual(4.5);
    }
  });
});

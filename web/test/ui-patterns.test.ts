import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

/**
 * One way to do a thing across tempa-web: nodes are chosen with NodePicker, harness ids are shown as labels,
 * and editors confirm destructive actions in a dialog. These read the source and fail on the old patterns, so
 * a new page cannot bring them back.
 */
const SRC = path.join(import.meta.dirname, "..", "src");

function sources(dir: string): { file: string; text: string }[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return sources(full);
    if (!entry.name.endsWith(".tsx") || entry.name.includes(".test.")) return [];
    return [{ file: path.relative(SRC, full), text: readFileSync(full, "utf8") }];
  });
}

const FILES = sources(SRC);

/** The old ways to choose a node, each with what it looked like. */
const OLD_NODE_CHOICES: { name: string; pattern: RegExp }[] = [
  { name: "indentation by repeated spaces or dots", pattern: /\{\s*"[\s\u00a0·.]+"\.repeat\(/ },
  { name: "indentation by a string template", pattern: /`\$\{"[\s\u00a0·.]+"\.repeat\(/ },
  {
    name: "a datalist of nodes",
    pattern: /<datalist\b[^>]*id="[^"]*node[^"]*"|<datalist\b[^>]*>\s*\{\s*\w*[nN]odes\)?\.map\(/,
  },
  { name: "an option with a node's path", pattern: /<option\b[^>]*>\s*\{[^}]*\.path\.join\(/ },
  { name: "a select for a node or parent", pattern: /<select\b[^>]*\b(id|name)="[^"]*(node|parent)[^"]*"/ },
  {
    name: "radios or checkboxes over nodes",
    pattern: /[nN]odes\)?\.map\([\s\S]{0,400}?type="(radio|checkbox)"/,
  },
];

describe("every node choice uses NodePicker", () => {
  it("finds the source files", () => {
    expect(FILES.length).toBeGreaterThan(50);
    expect(FILES.some((f) => f.file === path.join("components", "node-picker.tsx"))).toBe(true);
  });

  for (const { name, pattern } of OLD_NODE_CHOICES) {
    it(`has no ${name}`, () => {
      expect(FILES.filter((f) => pattern.test(f.text)).map((f) => f.file)).toEqual([]);
    });
  }

  it("the patterns catch what they are meant to", () => {
    const old = [
      '<option key={n.id}>{"\u00a0\u00a0".repeat(n.depth)}{n.name}</option>',
      '<select id="k-node" name="node">',
      '<datalist id="preview-nodes">',
      '<datalist id="x">{nodes.map((n) => <option key={n.id} value={n.id} />)}</datalist>',
      '<option key={n.id} value={n.id}>{n.path.join(" › ")}</option>',
      '{nodes.map((n) => (<label><input type="checkbox" /></label>))}',
    ];
    for (const text of old) {
      expect(
        OLD_NODE_CHOICES.some(({ pattern }) => pattern.test(text)),
        text,
      ).toBe(true);
    }
  });

  it("is used on every page that chooses a node", () => {
    const users = FILES.filter((f) => /<NodePicker\b/.test(f.text)).map((f) =>
      f.file.split(path.sep).join("/"),
    );
    for (const file of [
      "app/(app)/insights/page.tsx",
      "app/(app)/insights/work/page.tsx",
      "app/(app)/evidence/audit/page.tsx",
      "app/(app)/people/page.tsx",
      "components/subscriptions-view.tsx",
      "components/domains-view.tsx",
      "components/library-view.tsx",
      "components/drafts-view.tsx",
      "components/rollout-view.tsx",
      "components/asset-editor.tsx",
      "components/tree-editor.tsx",
      "components/policy-editor.tsx",
    ]) {
      expect(users).toContain(file);
    }
  });
});

describe("harness ids are shown as labels", () => {
  it("never renders a raw harness id", () => {
    const raw = /(?<!key=|\$)\{\s*\w+(?:\.\w+)*\.harness\s*\}/;
    expect(FILES.filter((f) => raw.test(f.text)).map((f) => f.file)).toEqual([]);
    expect(raw.test("<Mono>{d.harness} {d.harness_version}</Mono>")).toBe(true);
    expect(raw.test("<tr key={r.harness}>")).toBe(false);
  });
});

/** Editors and the destructive operations they send; each must be sent from inside a dialog. */
const EDITORS: Record<string, RegExp[]> = {
  "asset-editor.tsx": [/op: "delete_asset"/g, /\]: null \}/g],
  "tree-editor.tsx": [/op: "delete_node"/g, /unset: true/g],
  "policy-editor.tsx": [/op: "delete_bundle"/g, /op: "delete_policy_file"/g],
  "drafts-view.tsx": [/remove\.mutate\(/g, /discard\.mutate\(/g],
};

/** Where the dialogs of a file are: from `<Dialog` or `<ConfirmDialog` to its closing tag. */
function dialogSpans(text: string): [number, number][] {
  return [...text.matchAll(/<(ConfirmDialog|Dialog)\b[\s\S]*?<\/\1>/g)].map((m) => [
    m.index,
    m.index + m[0].length,
  ]);
}

describe("every delete or remove in an editor confirms in a dialog", () => {
  for (const [file, operations] of Object.entries(EDITORS)) {
    it(`${file}: each destructive operation is sent from a dialog`, () => {
      const text = readFileSync(path.join(SRC, "components", file), "utf8");
      const spans = dialogSpans(text);
      let found = 0;
      for (const operation of operations) {
        for (const m of text.matchAll(operation)) {
          found += 1;
          const inside = spans.some(([start, end]) => m.index > start && m.index < end);
          expect(inside, `${operation.source} at offset ${m.index} is outside a dialog`).toBe(true);
        }
      }
      expect(found).toBeGreaterThanOrEqual(operations.length);
    });

    it(`${file}: no "click again" confirmation inline`, () => {
      const text = readFileSync(path.join(SRC, "components", file), "utf8");
      expect(text).not.toMatch(/>\s*Keep it\s*</);
      expect(text).not.toMatch(/from the draft\s*<\/button>/);
    });
  }
});

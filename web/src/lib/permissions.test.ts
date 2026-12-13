import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { ROLE_PERMISSIONS } from "./permissions";

/** The UI's copy of the role table must say what tempa-api enforces (api/tempa_api/auth/principal.py). */
describe("ROLE_PERMISSIONS mirrors tempa-api", () => {
  const source = readFileSync(
    path.join(import.meta.dirname, "..", "..", "..", "api", "tempa_api", "auth", "principal.py"),
    "utf8",
  );
  const enumValues = new Map(
    [...source.matchAll(/^\s+([A-Z_]+) = "([a-z_.]+)"$/gm)].map((m) => [m[1]!, m[2]!]),
  );
  const all = [...enumValues.values()].sort();

  const roles = new Map<string, string[]>();
  for (const m of source.matchAll(/"(\w+)": frozenset\(([^)]*)\)/g)) {
    const body = m[2]!.trim();
    const perms =
      body === "Permission"
        ? all
        : [...body.matchAll(/P\.([A-Z_]+)/g)].map((p) => enumValues.get(p[1]!) ?? `unknown:${p[1]}`).sort();
    roles.set(m[1]!, perms);
  }

  it("parses the API's table", () => {
    expect(all.length).toBeGreaterThan(5);
    expect([...roles.keys()].sort()).toEqual(Object.keys(ROLE_PERMISSIONS).sort());
  });

  it.each(Object.keys(ROLE_PERMISSIONS))("%s has the same permissions", (role) => {
    expect([...ROLE_PERMISSIONS[role as keyof typeof ROLE_PERMISSIONS]].sort()).toEqual(roles.get(role));
  });
});

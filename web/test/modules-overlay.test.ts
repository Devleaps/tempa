// The modules' console pages in the web build (TEMPA-319, TEMPA-324, TEMPA-325): scripts/modules.mjs lays
// modules/<id>/web/app over the signed-in console and modules/<id>/web/public-app next to the public pages, like
// the plugin overlays over plugins/core.
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  findModules,
  overlayModules,
  publicPagePaths,
  selectedModules,
  slotModules,
  writeModulePages,
  writeModuleSlots,
} from "../scripts/modules.mjs";

let repo: string;
let web: string;

function put(path: string, text = "export default function Page() { return null; }\n") {
  mkdirSync(dirname(join(repo, path)), { recursive: true });
  writeFileSync(join(repo, path), text);
}

const GENERATED = join("src", "app", "(app)", "(modules)");
const PUBLIC = join("src", "app", "(public-modules)");

beforeEach(() => {
  repo = mkdtempSync(join(tmpdir(), "tempa-web-modules-"));
  web = join(repo, "web");
  put("web/src/app/(app)/evidence/audit/page.tsx");
  put("web/src/app/api/me/route.ts");
  put("web/src/app/pricing/page.tsx");
});

afterEach(() => rmSync(repo, { recursive: true, force: true }));

describe("the module overlay", () => {
  it("builds the Community console without modules", () => {
    expect(overlayModules(web, findModules(repo))).toEqual({});
    expect(existsSync(join(web, GENERATED))).toBe(false);
  });

  it("copies a module's pages and API routes into the console", () => {
    put("modules/reports/web/app/reports/page.tsx", "// reports\n");
    put("modules/reports/web/app/reports/[id]/page.tsx");
    put("modules/reports/web/app/api/reports/download/route.ts");
    const copied = overlayModules(web, findModules(repo));
    expect(Object.keys(copied)).toEqual(["reports"]);
    expect(readFileSync(join(web, GENERATED, "reports", "page.tsx"), "utf8")).toBe("// reports\n");
    expect(existsSync(join(web, GENERATED, "reports", "[id]", "page.tsx"))).toBe(true);
    expect(existsSync(join(web, GENERATED, "api", "reports", "download", "route.ts"))).toBe(true);
  });

  it("copies a module's public pages next to the core's public pages", () => {
    put("modules/shop/web/public-app/plans/page.tsx", "// plans\n");
    put("modules/shop/web/public-app/plans/_components/plans.tsx");
    put("modules/shop/web/app/billing/page.tsx");
    const copied = overlayModules(web, findModules(repo));
    expect(Object.keys(copied)).toEqual(["shop"]);
    expect(copied.shop!.sort()).toEqual(
      [
        join("billing", "page.tsx"),
        join("public-app", "plans", "_components", "plans.tsx"),
        join("public-app", "plans", "page.tsx"),
      ].sort(),
    );
    expect(readFileSync(join(web, PUBLIC, "plans", "page.tsx"), "utf8")).toBe("// plans\n");
    expect(existsSync(join(web, PUBLIC, "plans", "_components", "plans.tsx"))).toBe(true);
    expect(existsSync(join(web, GENERATED, "billing", "page.tsx"))).toBe(true);
    expect(existsSync(join(web, GENERATED, "plans"))).toBe(false);
  });

  it("finds a module that only has public pages", () => {
    put("modules/shop/web/public-app/signup/page.tsx");
    expect(findModules(repo).map((m) => [m.id, Boolean(m.app), Boolean(m.publicApp)])).toEqual([
      ["shop", false, true],
    ]);
    overlayModules(web, findModules(repo));
    expect(existsSync(join(web, PUBLIC, "signup", "page.tsx"))).toBe(true);
    expect(existsSync(join(web, GENERATED))).toBe(false);
  });

  it("removes the pages of a module that is gone", () => {
    put("modules/reports/web/app/reports/page.tsx");
    put("modules/reports/web/public-app/plans/page.tsx");
    overlayModules(web, findModules(repo));
    rmSync(join(repo, "modules"), { recursive: true });
    overlayModules(web, findModules(repo));
    expect(existsSync(join(web, GENERATED))).toBe(false);
    expect(existsSync(join(web, PUBLIC))).toBe(false);
  });

  it("leaves out the public pages of a module TEMPA_MODULES does not name", () => {
    put("modules/shop/web/public-app/plans/page.tsx");
    put("modules/reports/web/app/reports/page.tsx");
    overlayModules(web, findModules(repo, [], selectedModules("reports")));
    expect(existsSync(join(web, PUBLIC))).toBe(false);
    expect(existsSync(join(web, GENERATED, "reports", "page.tsx"))).toBe(true);
  });

  it("finds modules in the folders TEMPA_WEB_MODULES names", () => {
    const elsewhere = mkdtempSync(join(tmpdir(), "tempa-enterprise-"));
    try {
      mkdirSync(join(elsewhere, "evidence_plus", "app", "evidence-plus"), { recursive: true });
      mkdirSync(join(elsewhere, "audit_plus", "web", "app", "audit-plus"), { recursive: true });
      expect(findModules(repo, [elsewhere]).map((m) => m.id)).toEqual(["audit_plus", "evidence_plus"]);
    } finally {
      rmSync(elsewhere, { recursive: true, force: true });
    }
  });

  it("takes only the modules TEMPA_MODULES names", () => {
    put("modules/alpha/web/app/alpha/page.tsx");
    put("modules/beta/web/app/beta/page.tsx");
    put("modules/gamma/pyproject.toml", "");
    expect(findModules(repo, [], selectedModules("beta gamma")).map((m) => m.id)).toEqual(["beta"]);
    expect(findModules(repo, [], selectedModules("")).map((m) => m.id)).toEqual([]);
    expect(findModules(repo, [], selectedModules("all")).map((m) => m.id)).toEqual(["alpha", "beta"]);
    expect(findModules(repo, [], selectedModules(undefined)).map((m) => m.id)).toEqual(["alpha", "beta"]);
  });

  it("refuses a module TEMPA_MODULES names that is not there", () => {
    expect(() => findModules(repo, [], selectedModules("evidence,cloud"))).toThrow(
      "not there: evidence, cloud",
    );
  });

  it("refuses a page the core has", () => {
    put("modules/reports/web/app/evidence/audit/page.tsx");
    expect(() => overlayModules(web, findModules(repo))).toThrow("is a core page");
  });

  it("refuses an API route the core has", () => {
    put("modules/reports/web/app/api/me/route.ts");
    expect(() => overlayModules(web, findModules(repo))).toThrow("is a core page");
  });

  it("refuses a page two modules bring", () => {
    put("modules/alpha/web/app/reports/page.tsx");
    put("modules/beta/web/app/reports/page.tsx");
    expect(() => overlayModules(web, findModules(repo))).toThrow("modules alpha and beta both bring");
  });

  it("refuses a public page the core has, signed in or public", () => {
    put("modules/shop/web/public-app/pricing/page.tsx");
    expect(() => overlayModules(web, findModules(repo))).toThrow("pricing/page.tsx is a core page");
    rmSync(join(repo, "modules"), { recursive: true });
    put("modules/shop/web/public-app/evidence/audit/page.tsx");
    expect(() => overlayModules(web, findModules(repo))).toThrow("is a core page");
  });

  it("refuses a public page two modules bring, or one module's signed-in page", () => {
    put("modules/alpha/web/public-app/signup/page.tsx");
    put("modules/beta/web/public-app/signup/page.tsx");
    expect(() => overlayModules(web, findModules(repo))).toThrow("modules alpha and beta both bring");
    rmSync(join(repo, "modules", "beta"), { recursive: true });
    put("modules/beta/web/app/signup/page.tsx");
    expect(() => overlayModules(web, findModules(repo))).toThrow("modules alpha and beta both bring");
  });

  it("skips folders that are no module", () => {
    put("modules/Not-A-Module/web/app/x/page.tsx");
    put("modules/no_web/README.md", "");
    expect(findModules(repo)).toEqual([]);
  });
});

describe("the modules' public pages (module-pages.ts)", () => {
  it("lists the URL paths of the public pages, not their private folders or route groups", () => {
    put("modules/site/web/public-app/home/page.tsx");
    put("modules/site/web/public-app/home/_components/packages.tsx");
    put("modules/site/web/public-app/(offer)/pricing/page.tsx");
    put("modules/site/web/public-app/_shared/page.tsx");
    put("modules/site/web/app/billing/page.tsx");
    put("modules/site/web/public-app/api/contact/route.ts");
    const copied = overlayModules(web, findModules(repo));
    expect(publicPagePaths(copied)).toEqual(["/home", "/pricing"]);
  });

  it("writes them for the core to import, an empty list without modules", () => {
    writeModulePages(web, []);
    const file = join(web, "src", "generated", "module-pages.ts");
    expect(readFileSync(file, "utf8")).toContain("export const MODULE_PUBLIC_PAGES: readonly string[] = [];");
    writeModulePages(web, ["/home", "/pricing"]);
    expect(readFileSync(file, "utf8")).toContain('[\n  "/home",\n  "/pricing",\n];');
  });
});

describe("the slots the modules fill (module-slots.ts)", () => {
  it("finds the modules that bring their slot file", () => {
    put("modules/reports/web/app/_slots/reports.tsx");
    put("modules/reports/web/app/reports/page.tsx");
    put("modules/notes_pro/web/app/_slots/notes_pro.ts");
    put("modules/site/web/public-app/home/page.tsx");
    expect(slotModules(overlayModules(web, findModules(repo)))).toEqual(["notes_pro", "reports"]);
  });

  it("refuses another module's slot file, or anything else under _slots", () => {
    put("modules/reports/web/app/_slots/notes.tsx");
    expect(() => slotModules(overlayModules(web, findModules(repo)))).toThrow(/_slots\/reports\.tsx/);
  });

  it("writes them for the core to import, an empty list without modules", () => {
    writeModuleSlots(web, []);
    const file = join(web, "src", "generated", "module-slots.ts");
    expect(readFileSync(file, "utf8")).toContain("export const MODULE_SLOTS: readonly ModuleSlots[] = [];");
    writeModuleSlots(web, ["notes_pro", "reports"]);
    const text = readFileSync(file, "utf8");
    expect(text).toContain('import { slots as module0 } from "@/app/(app)/(modules)/_slots/notes_pro";');
    expect(text).toContain('import { slots as module1 } from "@/app/(app)/(modules)/_slots/reports";');
    expect(text).toContain("export const MODULE_SLOTS: readonly ModuleSlots[] = [module0, module1];");
  });
});

import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  PRIVATE_PLUGIN_REPOS,
  harnessGuides,
  loginCommand,
  loginTenant,
  prerequisites,
  terminalLogin,
} from "./get-started";
import { HARNESSES } from "./product";

interface SetupFile {
  install_path: string;
  harnesses: { id: string; name: string; support: string; commands: string[] }[];
}

const setup = JSON.parse(
  readFileSync(new URL("../../../api/tempa_api/harness_setup.json", import.meta.url), "utf8"),
) as SetupFile;

describe("the Get started guides", () => {
  it("cover every harness of the capability matrix, in the order the request named them", () => {
    expect(harnessGuides().map((g) => g.id)).toEqual([
      "claude-code",
      "copilot",
      "codex",
      "gemini-cli",
      "antigravity",
    ]);
    expect(
      harnessGuides()
        .map((g) => g.id)
        .sort(),
    ).toEqual(HARNESSES.map((h) => h.id).sort());
  });

  it("install with the commands `tempa setup` prints, so the page never drifts from the CLI", () => {
    for (const guide of harnessGuides()) {
      const harness = setup.harnesses.find((h) => h.id === guide.id)!;
      expect(guide.install, guide.id).toEqual(harness.commands);
      expect(guide.name, guide.id).toBe(harness.name);
    }
  });

  it("mark each harness as the capability matrix does, never more", () => {
    for (const guide of harnessGuides()) {
      const harness = HARNESSES.find((h) => h.id === guide.id)!;
      expect(guide.supported, guide.id).toBe(harness.supported);
    }
  });

  it("install Claude Code and Copilot from their own plugin repositories", () => {
    const [claude, copilot] = harnessGuides();
    expect(claude!.install).toEqual([
      "claude plugin marketplace add Devleaps/tempa-claude-code",
      "claude plugin install tempa@devleaps",
    ]);
    expect(copilot!.install[0]).toBe("copilot plugin marketplace add Devleaps/tempa-copilot");
    expect(claude!.login).toBe("/tempa:login");
  });

  it("ask for Node 20 in every harness", () => {
    for (const guide of harnessGuides())
      expect(guide.prerequisites.join(" "), guide.id).toContain("Node.js 20");
  });

  it("ask for no git credential for the public Claude Code and Copilot repositories (TEMPA-110)", () => {
    expect(setup.install_path).toBe("public");
    for (const guide of harnessGuides().filter((g) => g.id === "claude-code" || g.id === "copilot")) {
      expect(PRIVATE_PLUGIN_REPOS, guide.id).not.toContain(guide.repository);
      expect(prerequisites(guide), guide.id).toEqual(guide.prerequisites);
    }
  });

  it("install every plugin from its own public repository, with no git credential to set up", () => {
    const guides = harnessGuides();
    expect(guides.map((g) => [g.id, g.repository])).toEqual([
      ["claude-code", "Devleaps/tempa-claude-code"],
      ["copilot", "Devleaps/tempa-copilot"],
      ["codex", "Devleaps/tempa-codex"],
      ["gemini-cli", "Devleaps/tempa-gemini-cli"],
      ["antigravity", "Devleaps/tempa-antigravity"],
    ]);
    for (const guide of guides) {
      expect(prerequisites(guide), guide.id).toEqual(guide.prerequisites);
      expect(guide.install.join(" "), guide.id).toContain(guide.repository);
      expect(guide.install.join(" "), guide.id).not.toMatch(/Devleaps\/tempa(?![-\w])/);
    }
  });

  it("ask for a git credential, without saying why, where a plugin repository is private", () => {
    const codex = harnessGuides().find((g) => g.id === "codex")!;
    const text = prerequisites(codex, ["Devleaps/tempa-codex"]).join(" ");
    expect(text).toContain("gh auth setup-git");
    expect(text).not.toContain("private");
    expect(text).not.toContain("ask your Tempa admin");
  });
});

describe("the login's tenant", () => {
  it("is named when the viewer works in a tenant other than their sign-in's", () => {
    expect(loginTenant({ tenant: "coa", signin_tenant: "devleaps" })).toBe("coa");
    expect(loginCommand("/tempa:login", "coa")).toBe("/tempa:login --tenant coa");
    expect(terminalLogin("coa")).toBe("tempa login --tenant coa");
  });

  it("is named for a sign-in without a tenant of its own (TEMPA-113)", () => {
    expect(loginTenant({ tenant: "coa", signin_tenant: null })).toBe("coa");
  });

  it("is left out in the sign-in's own tenant, and when an older API does not say", () => {
    expect(loginTenant({ tenant: "coa", signin_tenant: "coa" })).toBeNull();
    expect(loginTenant({ tenant: "coa" })).toBeNull();
    expect(loginCommand("/tempa:login", null)).toBe("/tempa:login");
    expect(terminalLogin(null)).toBe("tempa login");
  });
});

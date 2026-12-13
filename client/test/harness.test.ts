import { readFileSync, writeFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import type { Decision } from "../src/generated/index.js";
import type { Capability } from "../src/harness/adapter.js";
import { CAPABILITIES } from "../src/harness/adapter.js";
import { decisionToPreToolUse, parsePayload, postToolUse } from "../src/harness/claude-code.js";
import { DEGRADE_RULES, askAsDeny, degradeDecision } from "../src/harness/degrade.js";
import { ANTIGRAVITY, CLAUDE_CODE, CODEX, COPILOT, GEMINI_CLI } from "../src/harness/matrices.js";
import {
  HARNESSES,
  HarnessNotSupported,
  capabilityTable,
  harnessIds,
  harnessMatricesJson,
  lookupHarness,
} from "../src/harness/registry.js";
import { testContext } from "./helpers.js";

const schemaHarnesses = (
  JSON.parse(readFileSync(new URL("../../schema/event.json", import.meta.url), "utf8")) as {
    $defs: { Harness: { enum: string[] } };
  }
).$defs.Harness.enum;

const ask: Decision = {
  decision: "ask",
  reason: "force-pushing rewrites shared history",
  guidance: "Push to a new branch instead.",
  policy_ids: ["universal/git"],
  bundle_version: "v7",
};

function level(harness: typeof CODEX, capability: Capability): string {
  const support = harness.capabilities[capability];
  return support.level === "degraded" ? `degraded:${support.rule}` : support.level;
}

describe("harness registry", () => {
  it("knows every harness in the event schema, and nothing else", () => {
    expect([...harnessIds()].sort()).toEqual([...schemaHarnesses].sort());
    expect(schemaHarnesses).toContain("gemini-cli");
  });

  it("implements Claude Code, Copilot, Codex, Gemini CLI and Antigravity", () => {
    for (const id of ["claude-code", "copilot", "codex", "gemini-cli", "antigravity"]) {
      expect(lookupHarness(id)?.adapter?.descriptor.id).toBe(id);
      expect(lookupHarness(id)?.descriptor.support).toBe("supported");
    }
    expect(lookupHarness("emacs")).toBeUndefined();
    // Not an inherited property either.
    expect(lookupHarness("toString")).toBeUndefined();
  });

  it("gives every harness a full matrix whose degraded entries name a rule for that capability", () => {
    for (const { descriptor } of Object.values(HARNESSES)) {
      expect(Object.keys(descriptor.capabilities).sort()).toEqual([...CAPABILITIES].sort());
      for (const capability of CAPABILITIES) {
        const support = descriptor.capabilities[capability];
        expect(support.how, `${descriptor.id} ${capability}`).not.toBe("");
        if (support.level === "degraded") expect(DEGRADE_RULES[support.rule].capability).toBe(capability);
      }
    }
  });
});

describe("capability matrices (research in TEMPA-E14, E15, E16)", () => {
  it("Claude Code supports everything natively and fails closed", () => {
    for (const capability of CAPABILITIES) expect(level(CLAUDE_CODE, capability)).toBe("native");
    expect(CLAUDE_CODE.failMode).toBe("closed");
  });

  it("Codex has no ask, packs standards into AGENTS.md and turns commands into skills", () => {
    expect(level(CODEX, "ask")).toBe("degraded:ask-as-deny");
    expect(level(CODEX, "standards")).toBe("degraded:standards-within-size-cap");
    expect(level(CODEX, "commands")).toBe("degraded:commands-as-skills");
    expect(level(CODEX, "telemetry")).toBe("degraded:telemetry-without-cost");
    for (const c of ["skills", "subagents", "deny", "mcp_proxy", "lock_down"] as const)
      expect(level(CODEX, c)).toBe("native");
    expect(CODEX.failMode).toBe("open");
  });

  it("Gemini CLI asks from its hooks (v0.36.0 and newer) and has a lock-down developers can bypass", () => {
    expect(level(GEMINI_CLI, "lock_down")).toBe("degraded:lock-down-advisory");
    expect(level(GEMINI_CLI, "telemetry")).toBe("degraded:telemetry-without-cost");
    for (const c of ["standards", "skills", "commands", "subagents", "deny", "ask", "mcp_proxy"] as const)
      expect(level(GEMINI_CLI, c)).toBe("native");
    expect(GEMINI_CLI.failMode).toBe("open");
    expect(GEMINI_CLI.support).toBe("supported");
  });

  it("Copilot has a real ask, no decision telemetry, and fails open on timeout", () => {
    expect(level(COPILOT, "ask")).toBe("native");
    expect(level(COPILOT, "telemetry")).toBe("degraded:decisions-from-hook");
    // The Copilot CLI has no command files; a skill is invoked as /<name> (TEMPA-162).
    expect(level(COPILOT, "commands")).toBe("degraded:commands-as-skills");
    for (const c of ["standards", "skills", "subagents", "deny", "mcp_proxy", "lock_down"] as const)
      expect(level(COPILOT, c)).toBe("native");
    expect(COPILOT.failMode).toBe("open-on-timeout");
  });

  it("Antigravity asks with force_ask (TEMPA-179), exports no telemetry, and fails closed in agy -p (TEMPA-185)", () => {
    expect(level(ANTIGRAVITY, "telemetry")).toBe("degraded:telemetry-from-hook");
    expect(level(ANTIGRAVITY, "commands")).toBe("degraded:commands-as-skills");
    expect(level(ANTIGRAVITY, "lock_down")).toBe("degraded:lock-down-advisory");
    for (const c of ["standards", "skills", "subagents", "deny", "ask", "mcp_proxy"] as const)
      expect(level(ANTIGRAVITY, c)).toBe("native");
    expect(ANTIGRAVITY.failMode).toBe("closed");
    expect(ANTIGRAVITY.support).toBe("supported");
  });

  it("is documented in docs/harnesses.md exactly as in the code", () => {
    const doc = readFileSync(new URL("../../docs/harnesses.md", import.meta.url), "utf8");
    expect(doc).toContain(capabilityTable());
    for (const id of Object.keys(DEGRADE_RULES)) expect(doc).toContain(`\`${id}\``);
  });

  it("reaches the control plane as api/tempa_api/harnesses.json, generated from the code (TEMPA-139)", () => {
    const file = new URL("../../api/tempa_api/harnesses.json", import.meta.url);
    if (process.env.TEMPA_WRITE_HARNESSES) writeFileSync(file, harnessMatricesJson());
    const committed = readFileSync(file, "utf8");
    expect(committed, "run TEMPA_WRITE_HARNESSES=1 pnpm --filter @devleaps/tempa test harness").toBe(
      harnessMatricesJson(),
    );
    const parsed = JSON.parse(committed) as {
      harnesses: { id: string; capabilities: Record<string, { level: string; rule?: string }> }[];
    };
    expect(parsed.harnesses.map((h) => h.id)).toEqual(harnessIds());
    expect(parsed.harnesses.find((h) => h.id === "codex")?.capabilities.ask).toMatchObject({
      level: "degraded",
      rule: "ask-as-deny",
    });
  });
});

describe("degrade rules", () => {
  it("turns ask into a deny that tells the developer how to go on", () => {
    const degraded = askAsDeny(ask, "Codex");
    expect(degraded.decision).toBe("deny");
    expect(degraded.reason).toContain("force-pushing rewrites shared history");
    expect(degraded.reason).toContain("Codex cannot ask you to confirm");
    expect(degraded.reason).toMatch(/To go on/);
    expect(degraded.policy_ids).toEqual(["universal/git"]);
    expect(degraded.guidance).toBe("Push to a new branch instead.");
    expect(degraded.bundle_version).toBe("v7");
  });

  it("is pure and leaves other decisions alone", () => {
    const before = structuredClone(ask);
    askAsDeny(ask, "Codex");
    expect(ask).toEqual(before);
    for (const kind of ["allow", "deny", "guidance", "defer"] as const) {
      const d: Decision = { ...ask, decision: kind };
      expect(askAsDeny(d, "Codex")).toBe(d);
    }
  });

  it("works on a bare verdict without a reason, like the offline rules", () => {
    expect(askAsDeny({ decision: "ask" as const }, "Gemini CLI")).toMatchObject({
      decision: "deny",
      reason: expect.stringMatching(/^A policy asks for confirmation\. Gemini CLI cannot ask/),
    });
  });

  it("applies per harness from the capability matrix", () => {
    expect(degradeDecision(ask, CLAUDE_CODE)).toBe(ask);
    expect(degradeDecision(ask, COPILOT)).toBe(ask);
    expect(degradeDecision(ask, CODEX).decision).toBe("deny");
    // Gemini CLI's older versions are degraded by its adapter, which knows the version (TEMPA-152).
    expect(degradeDecision(ask, GEMINI_CLI)).toBe(ask);
    const deny: Decision = { ...ask, decision: "deny" };
    expect(degradeDecision(deny, CODEX)).toBe(deny);
  });
});

describe("the Claude Code adapter", () => {
  const adapter = HARNESSES["claude-code"].adapter;
  if (!adapter) throw new Error("claude-code has no adapter");

  it("parses payloads and maps events like before", () => {
    const text = JSON.stringify({ hook_event_name: "Stop", session_id: "s", cwd: "/w" });
    const payload = adapter.parsePayload(text);
    expect(payload).toEqual(parsePayload(text));
    expect(adapter.toEvent(payload, { harnessVersion: "2", repo: null, now: 0 })).toMatchObject({
      type: "turn.stop",
      harness: "claude-code",
    });
    const unknown = adapter.parsePayload(
      JSON.stringify({ hook_event_name: "Notification", session_id: "s", cwd: "/" }),
    );
    expect(adapter.toEvent(unknown, { harnessVersion: "2", repo: null, now: 0 })).toBeUndefined();
  });

  it("answers decisions in Claude Code's format, ask included", () => {
    expect(adapter.respond(ask, "tool.pre")).toEqual(decisionToPreToolUse(ask));
    expect(adapter.respond(ask, "tool.pre")).toMatchObject({
      hookSpecificOutput: { permissionDecision: "ask" },
    });
    const deny: Decision = { ...ask, decision: "deny" };
    expect(adapter.respond(deny, "tool.post")).toEqual(postToolUse(deny));
  });

  it("points at the Claude Code renderer", () => {
    expect(adapter.renderer?.id).toBe("claude-code");
  });
});

describe("tempa hook --harness", () => {
  it("would fail closed for a harness that is known but planned (none is, since TEMPA-178)", () => {
    expect(new HarnessNotSupported({ ...GEMINI_CLI, support: "planned" }).message).toBe(
      "Gemini CLI is not supported yet (TEMPA-E15); supported: claude-code, codex, gemini-cli, copilot, antigravity",
    );
    expect(Object.values(HARNESSES).filter((e) => !e.adapter)).toEqual([]);
  });

  it("rejects a harness it does not know, listing the ones it does", async () => {
    const ctx = testContext();
    expect(await run(["hook", "--harness", "emacs"], ctx)).toBe(2);
    expect(ctx.out).toEqual([]);
    expect(ctx.err[0]).toContain(
      "Unknown harness: emacs (known: claude-code, codex, gemini-cli, copilot, antigravity)",
    );
  });
});

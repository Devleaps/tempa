// The launchers when tempa crashes during a hook (fix/windows-exit-crash): 0.1.7's CLI could die at exit on Windows
// (Node's libuv assertion, status 127 in Git Bash) after it had written its answer, and the launchers then blocked
// every event, Stop included. Now an event that cannot stop anything is let through (exit 0), and a gate gets the
// answer tempa already wrote, or still fails closed (exit 2) without one. tempa-launch (sh), tempa-launch.ps1 and
// tempa-launch.mjs share one list of the events that are not gates.
import { spawnSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { tempDir } from "./helpers.js";

const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
const bin = join(repoRoot, "plugins/core/bin");
const posix = process.platform !== "win32";
const windows = process.platform === "win32";
const read = (path: string) => readFileSync(join(repoRoot, path), "utf8");

function nonGatesOf(): Record<"sh" | "ps1" | "mjs", string[]> {
  const sh = /^NON_GATES='([^']*)'$/m.exec(read("plugins/core/bin/tempa-launch"))?.[1] ?? "";
  const ps1 = /^\$nonGates = @\(([^)]*)\)$/m.exec(read("plugins/core/bin/tempa-launch.ps1"))?.[1] ?? "";
  const mjs =
    /const NON_GATES = new Set\(\[([^\]]*)\]\)/.exec(read("plugins/core/bin/tempa-launch.mjs"))?.[1] ?? "";
  const names = (text: string) => [...text.matchAll(/[A-Za-z]+/g)].map((m) => m[0]).sort();
  return { sh: sh.split("|").sort(), ps1: names(ps1), mjs: names(mjs) };
}

/** The events each harness's plugin registers, as the harness names them, and which of them are gates. */
const HARNESSES: Record<string, { hooks: string; key: string; gates: string[] }> = {
  "claude-code": {
    hooks: "plugins/overlays/claude-code/hooks/hooks.json",
    key: "hooks",
    gates: ["PreToolUse", "UserPromptSubmit"],
  },
  codex: {
    hooks: "plugins/overlays/codex/hooks/hooks.json",
    key: "hooks",
    gates: ["PreToolUse", "UserPromptSubmit"],
  },
  copilot: {
    hooks: "plugins/overlays/copilot/com.github.copilot/hooks/hooks.json",
    key: "hooks",
    gates: ["preToolUse", "userPromptSubmitted"],
  },
  "gemini-cli": {
    hooks: "plugins/overlays/gemini-cli/hooks/hooks.json",
    key: "hooks",
    gates: ["BeforeTool", "BeforeAgent"],
  },
  antigravity: {
    hooks: "plugins/overlays/antigravity/hooks.json",
    key: "tempa",
    gates: ["PreToolUse", "PreInvocation"],
  },
};

function registered(harness: string): string[] {
  const spec = HARNESSES[harness] as { hooks: string; key: string };
  const parsed = JSON.parse(read(spec.hooks)) as Record<string, Record<string, unknown>>;
  return Object.keys(parsed[spec.key] ?? {});
}

describe("the events that are not gates", () => {
  it("are the same list in all three launchers", () => {
    const { sh, ps1, mjs } = nonGatesOf();
    expect(sh.length).toBeGreaterThan(5);
    expect(ps1).toEqual(sh);
    expect(mjs).toEqual(sh);
  });

  it.each(Object.keys(HARNESSES))("leave exactly %s's tool and prompt events as gates", (harness) => {
    const nonGates = new Set(nonGatesOf().sh);
    const events = registered(harness);
    expect(events.length).toBeGreaterThan(3);
    for (const event of events) {
      const gate = (HARNESSES[harness]?.gates ?? []).includes(event);
      expect(nonGates.has(event), `${harness} ${event}`).toBe(!gate);
    }
  });
});

/** A tempa that reads its input, writes FAKE_ANSWER if set, and ends with FAKE_STATUS. */
function fakeCli(): string {
  const path = join(tempDir(), "tempa.mjs");
  writeFileSync(
    path,
    [
      'import { readFileSync } from "node:fs";',
      "readFileSync(0);",
      'if (process.env.FAKE_ANSWER) process.stdout.write(process.env.FAKE_ANSWER + "\\n");',
      "process.exitCode = Number(process.env.FAKE_STATUS ?? 0);",
      "",
    ].join("\n"),
  );
  return path;
}
const cli = fakeCli();

/** Windows needs the session's other variables (PowerShell is slow to start without them); never Tempa's own. */
const inherited: Record<string, string> = windows
  ? Object.fromEntries(
      Object.entries(process.env).flatMap(([k, v]) =>
        v === undefined || k.toUpperCase().startsWith("TEMPA_") ? [] : [[k, v]],
      ),
    )
  : { PATH: "/usr/bin:/bin" };

interface Crash {
  answer?: string;
  status: number;
}

function env(crash: Crash): Record<string, string> {
  const home = tempDir();
  return {
    ...inherited,
    HOME: home,
    USERPROFILE: home,
    TEMPA_HOME: join(home, ".tempa"),
    TEMPA_LAUNCH_PATH_ONLY: "1",
    TEMPA_NODE: process.execPath,
    TEMPA_CLI: cli,
    FAKE_STATUS: String(crash.status),
    ...(crash.answer ? { FAKE_ANSWER: crash.answer } : {}),
  };
}

type Runner = (
  args: string[],
  input: string,
  crash: Crash,
) => { code: number | null; stdout: string; stderr: string };

const run =
  (command: string, prefix: string[]): Runner =>
  (args, input, crash) => {
    const r = spawnSync(command, [...prefix, ...args], {
      input,
      encoding: "utf8",
      env: env(crash),
      timeout: 60_000,
    });
    return { code: r.status, stdout: r.stdout, stderr: r.stderr };
  };

function findPowerShell(): string | undefined {
  if (windows)
    return join(
      process.env.SystemRoot ?? "C:\\Windows",
      "System32",
      "WindowsPowerShell",
      "v1.0",
      "powershell.exe",
    );
  const found = spawnSync("sh", ["-c", "command -v pwsh"], { encoding: "utf8" }).stdout.trim();
  return found || undefined;
}
const powershell = findPowerShell();

const DENY = JSON.stringify({
  hookSpecificOutput: { hookEventName: "PreToolUse", permissionDecision: "deny" },
});
const event = (name: string, extra: Record<string, unknown> = {}) =>
  JSON.stringify({ hook_event_name: name, session_id: "s", cwd: "/", ...extra });

/** The crash behaviour every launcher shares; `harness` and `extra` say how a hook line calls it. */
function crashCases(name: string, launch: Runner | undefined, harness: string, eventArg: boolean): void {
  const SLOW = { timeout: 120_000 };
  describe.skipIf(!launch)(name, SLOW, () => {
    const call = (ev: string, crash: Crash, input = event(ev)) =>
      (launch as Runner)(["hook", "--harness", harness, ...(eventArg ? ["--event", ev] : [])], input, crash);
    const { gates } = HARNESSES[harness] as { gates: string[] };
    const nonGates = registered(harness).filter((e) => !gates.includes(e));

    it("passes tempa's own exit codes and answer through unchanged", () => {
      const ok = call(gates[0] as string, { status: 0, answer: DENY });
      expect(ok.code).toBe(0);
      expect(JSON.parse(ok.stdout)).toEqual(JSON.parse(DENY));
      // Antigravity ignores exit codes: tempa-launch.mjs answers a failed gate itself (TEMPA-185).
      expect(call(gates[0] as string, { status: 2 }).code).toBe(harness === "antigravity" ? 0 : 2);
    });

    it("lets an event that cannot stop anything through when tempa crashes (status 127)", () => {
      for (const ev of nonGates) {
        const r = call(ev, { status: 127 });
        expect(r.code, `${ev}: ${r.stderr}`).toBe(0);
        expect(r.stderr).toContain("status 127");
        expect(r.stderr).not.toContain("blocking (fail closed)");
      }
    });

    it("passes on a gate's answer that tempa wrote before crashing", () => {
      for (const ev of gates) {
        const r = call(ev, { status: 127, answer: DENY });
        expect(r.code, `${ev}: ${r.stderr}`).toBe(0);
        expect(JSON.parse(r.stdout)).toEqual(JSON.parse(DENY));
        expect(r.stderr).toContain("after answering");
      }
    });

    it("passes on an allow ({}, no opinion) that tempa wrote before crashing", () => {
      for (const ev of gates) {
        const r = call(ev, { status: 127, answer: "{}" });
        expect(r.code, `${ev}: ${r.stderr}`).toBe(0);
        expect(r.stdout.trim()).toBe("{}");
        expect(r.stderr).toContain("after answering");
      }
    });

    it("fails closed on a gate when tempa crashed without an answer, or with half of one", () => {
      for (const ev of gates) {
        for (const answer of [undefined, '{"hookSpecificOutput":{"permissionDecision"']) {
          const r = call(ev, { status: 127, ...(answer ? { answer } : {}) });
          if (harness === "antigravity") {
            // Antigravity ignores exit codes: tempa-launch.mjs answers for the hook instead (TEMPA-185).
            expect(r.code).toBe(0);
            expect(r.stdout).not.toContain("permissionDecision");
            expect(r.stderr).toContain("fail closed");
            continue;
          }
          expect(r.code, `${ev}: ${r.stderr}`).toBe(2);
          expect(r.stderr).toContain("blocking (fail closed)");
        }
      }
    });

    if (!eventArg)
      it("treats an input that names a gate anywhere, or no event at all, as a gate", () => {
        const smuggled = event("Stop", { tool_input: { hook_event_name: gates[0] } });
        expect(call("Stop", { status: 127 }, smuggled).code).toBe(2);
        expect(call("Stop", { status: 127 }, '{"session_id":"s"}').code).toBe(2);
      });
  });
}

const sh = posix ? run("/bin/sh", [join(bin, "tempa-launch")]) : undefined;
const ps = powershell
  ? run(powershell, [
      "-NoLogo",
      "-NoProfile",
      "-NonInteractive",
      "-ExecutionPolicy",
      "Bypass",
      "-File",
      join(bin, "tempa-launch.ps1"),
    ])
  : undefined;
const mjs = run(process.execPath, [join(bin, "tempa-launch.mjs")]);

crashCases("tempa-launch (sh) for Claude Code", sh, "claude-code", false);
crashCases("tempa-launch (sh) for Codex", sh, "codex", false);
crashCases("tempa-launch (sh) for Copilot", sh, "copilot", true);
crashCases("tempa-launch.ps1 for Claude Code", ps, "claude-code", false);
crashCases("tempa-launch.ps1 for Copilot", ps, "copilot", true);
// tempa-launch.mjs runs tempa-launch on macOS and Linux and tempa-launch.ps1 on Windows (PowerShell is always there).
crashCases("tempa-launch.mjs for the Gemini CLI", posix || powershell ? mjs : undefined, "gemini-cli", false);
crashCases("tempa-launch.mjs for Antigravity", posix || powershell ? mjs : undefined, "antigravity", true);

describe.skipIf(!posix)("tempa-launch with a standalone binary that crashes", () => {
  it("does not run the hook a second time with Node when the binary answered before exiting 127", () => {
    const dir = tempDir();
    const binary = join(dir, "tempa");
    writeFileSync(binary, `#!/bin/sh\ncat >/dev/null\necho '${DENY}'\nexit 127\n`, { mode: 0o755 });
    const r = spawnSync("/bin/sh", [join(bin, "tempa-launch"), "hook", "--harness", "claude-code"], {
      input: event("PreToolUse"),
      encoding: "utf8",
      env: { ...env({ status: 0 }), TEMPA_CLI: "", TEMPA_BINARY: binary },
    });
    expect(r.status).toBe(0);
    expect(JSON.parse(r.stdout)).toEqual(JSON.parse(DENY));
    expect(r.stderr).not.toContain("trying Node");
  });
});

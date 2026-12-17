// scripts/tempa.cmd, the `tempa` command /tempa:install-cli puts on the PATH for PowerShell and cmd on Windows: it
// reads the launcher path the shell launcher recorded through Git Bash (/c/Users/...) and runs its Windows twin,
// tempa-launch.cmd. Runs on Windows only (the Windows CI job); elsewhere scripts/tempa is the command.
import { spawnSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { tempDir } from "./helpers.js";

const script = fileURLToPath(new URL("../../plugins/core/scripts/tempa.cmd", import.meta.url));

/** C:\Users\x\dir as Git Bash writes it: /c/Users/x/dir. */
const msys = (path: string) => `/${path[0]?.toLowerCase()}${path.slice(2).replaceAll("\\", "/")}`;

function run(tempaHome: string, ...args: string[]) {
  return spawnSync("cmd.exe", ["/d", "/c", script, ...args], {
    encoding: "utf8",
    env: { ...process.env, TEMPA_HOME: tempaHome },
  });
}

describe.skipIf(process.platform !== "win32")("tempa.cmd (Windows)", () => {
  it("runs tempa-launch.cmd next to the launcher Git Bash recorded, with the arguments and its exit code", () => {
    const plugin = tempDir();
    mkdirSync(join(plugin, "bin"));
    writeFileSync(join(plugin, "bin", "tempa-launch"), "#!/bin/sh\n");
    writeFileSync(join(plugin, "bin", "tempa-launch.cmd"), "@echo off\r\necho launched %*\r\nexit /b 3\r\n");
    const home = tempDir();
    writeFileSync(join(home, "launcher-path"), `${msys(join(plugin, "bin", "tempa-launch"))}\n`);
    const result = run(home, "--version");
    expect(result.stdout).toContain("launched --version");
    expect(result.status).toBe(3);
  });

  it("says how to fix it when no launcher was recorded", () => {
    const result = run(tempDir(), "--version");
    expect(result.status).toBe(127);
    expect(result.stderr).toContain("start Claude Code once, or run /tempa:install-cli again");
  });
});

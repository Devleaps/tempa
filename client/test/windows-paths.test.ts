// Windows paths and files (TEMPA-115), checked on every platform.
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { onPath } from "../src/fsutil.js";
import { blockEntries, excludeEntry, excludeMarkers, updateExcludeBlock } from "../src/render/local-files.js";
import { tempDir } from "./helpers.js";

describe("Windows paths (TEMPA-115)", () => {
  it("writes exclude entries with /, never \\ (a git pattern escape)", () => {
    expect(excludeEntry(".claude\\rules\\tempa-python.md")).toBe("/.claude/rules/tempa-python.md");
    expect(excludeEntry(".claude/rules/tempa-python.md")).toBe("/.claude/rules/tempa-python.md");
  });

  it("finds and replaces Tempa's block in an exclude file a Windows editor saved with CRLF", () => {
    const markers = excludeMarkers();
    const crlf = [
      "# git ls-files --others --exclude-from=.git/info/exclude",
      "*.log",
      markers.begin,
      "/old",
      markers.end,
      "",
    ].join("\r\n");
    expect(blockEntries(crlf, markers)).toEqual(["/old"]);
    const updated = updateExcludeBlock(crlf, ["/new"]);
    expect(updated).toBe(
      [
        "# git ls-files --others --exclude-from=.git/info/exclude",
        "*.log",
        "",
        markers.begin,
        "/new",
        markers.end,
        "",
      ].join("\n"),
    );
    expect(updated.match(new RegExp(markers.beginPrefix, "g"))).toHaveLength(1);
  });

  it("finds a program on a Windows PATH through PATHEXT", () => {
    const dir = tempDir();
    writeFileSync(join(dir, "tempa.cmd"), "@echo off\r\n", { mode: 0o755 });
    mkdirSync(join(dir, "claude"), { recursive: true }); // a directory is not a program
    const env = { PATH: `C:\\nowhere;${dir}`, PATHEXT: ".COM;.EXE;.BAT;.CMD" };
    expect(onPath(env, "tempa", "win32")).toBe(join(dir, "tempa.cmd"));
    expect(onPath(env, "claude", "win32")).toBeUndefined();
  });
});

import { defineConfig } from "vitest/config";

// Many tests spawn git, node or the CLI (fixture repos, end-to-end hooks). Windows runners start processes
// several times slower than Linux, so a test that takes about 1.5 s on Linux can exceed vitest's 5 s default
// there (#367). Give Windows more room; keep vitest's defaults elsewhere so a slow test still shows up.
const WINDOWS = process.platform === "win32";

export default defineConfig({
  test: {
    testTimeout: WINDOWS ? 20_000 : 5_000,
    hookTimeout: WINDOWS ? 20_000 : 10_000,
    // Fixture repos must not see the developer's global git config (a global ignore file would hide
    // exactly the files the renderer tests check).
    env: { GIT_CONFIG_GLOBAL: "/dev/null", GIT_CONFIG_NOSYSTEM: "1" },
  },
});

// `node client/build-plugins.mjs [--out <dir>] [--cli <tempa.js>] [--harness <id>]... [--root <repo>]
// [--repos-out <dir>]`: assembles and checks every harness's plugin (docs/harnesses.md#plugin-packaging), and with
// --repos-out each plugin repository's tree (TEMPA-171). Exit 1 on any problem.
// `--released` only prints `<harness> <branch>` per released plugin, `--repos` `<harness> <owner/name>` per plugin
// repository.
import { readFileSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { parseArgs } from "node:util";

import type { HarnessId } from "../src/harness/adapter.js";
import { PLUGIN_SPECS, buildPlugins, pluginRepos, releases } from "./build.js";

export function main(argv: string[], defaultRoot: string): number {
  const { values } = parseArgs({
    args: argv,
    options: {
      root: { type: "string" },
      out: { type: "string" },
      cli: { type: "string" },
      harness: { type: "string", multiple: true },
      released: { type: "boolean" },
      repos: { type: "boolean" },
      "repos-out": { type: "string" },
    },
  });
  if (values.released || values.repos) {
    // For release-cli.yml: which plugins to commit to which branch or repository, without building.
    for (const line of values.repos ? pluginRepos() : releases()) process.stdout.write(`${line}\n`);
    return 0;
  }
  const repoRoot = resolve(values.root ?? defaultRoot);
  const unknown = (values.harness ?? []).filter((h) => !Object.hasOwn(PLUGIN_SPECS, h));
  if (unknown.length > 0) {
    process.stderr.write(
      `unknown harness ${unknown.join(", ")}; known: ${Object.keys(PLUGIN_SPECS).join(", ")}\n`,
    );
    return 2;
  }
  const { version } = JSON.parse(readFileSync(join(repoRoot, "client/package.json"), "utf8")) as {
    version: string;
  };
  const out = resolve(values.out ?? join(repoRoot, "dist/plugins"));
  const reposOut = values["repos-out"];
  const results = buildPlugins({
    repoRoot,
    out,
    version,
    cli: values.cli ? resolve(values.cli) : undefined,
    harnesses: values.harness as HarnessId[] | undefined,
    ...(reposOut ? { reposOut: resolve(reposOut) } : {}),
  });
  let failed = false;
  for (const r of results) {
    const where = relative(process.cwd(), r.dir) || ".";
    const release = r.released ? `released to ${r.releaseBranch}` : "CI artifact only";
    process.stdout.write(`${r.harness}: ${r.files.size} files (${release}) -> ${where}\n`);
    if (r.repo) {
      const repoWhere = relative(process.cwd(), r.repo.dir) || ".";
      process.stdout.write(
        `${r.harness}: repository ${r.repo.name}, ${r.repo.files.size} files -> ${repoWhere}\n`,
      );
    }
    for (const error of r.errors) process.stderr.write(`${r.harness}: ${error}\n`);
    failed ||= r.errors.length > 0;
  }
  return failed ? 1 : 0;
}

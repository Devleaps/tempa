// TEMPA-122 spike, question 4: bundle size and per-call latency of local evaluation as a fresh process.
// Usage: node bench.mjs [runs]   (run ./build.sh first)
import { execFileSync, spawnSync } from "node:child_process";
import { copyFileSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { performance } from "node:perf_hooks";
import { gzipSync } from "node:zlib";

import { build } from "esbuild";

const require = createRequire(import.meta.url);
const runs = Number(process.argv[2] ?? 30);
const out = "build/hook";
mkdirSync(out, { recursive: true });

await build({
  entryPoints: ["hook-entry.mjs"],
  bundle: true,
  minify: true,
  platform: "node",
  format: "esm",
  target: "node20",
  outfile: `${out}/hook.mjs`,
  banner: { js: "import{createRequire as __cr}from'module';const require=__cr(import.meta.url);" },
  logLevel: "warning",
});
copyFileSync("build/policy.wasm", `${out}/policy.wasm`);
copyFileSync(require.resolve("tree-sitter-bash/tree-sitter-bash.wasm"), `${out}/tree-sitter-bash.wasm`);
copyFileSync(require.resolve("web-tree-sitter/web-tree-sitter.wasm"), `${out}/web-tree-sitter.wasm`);

const sizes = {};
for (const f of ["hook.mjs", "policy.wasm", "tree-sitter-bash.wasm", "web-tree-sitter.wasm"]) {
  const bytes = readFileSync(`${out}/${f}`);
  sizes[f] = { bytes: statSync(`${out}/${f}`).size, gzip: gzipSync(bytes, { level: 9 }).length };
}
sizes.total = Object.values(sizes).reduce(
  (a, s) => ({ bytes: a.bytes + s.bytes, gzip: a.gzip + s.gzip }),
  { bytes: 0, gzip: 0 },
);

const event = {
  session_id: "bench",
  source_client: "claude_code",
  tool_name: "Bash",
  tool_is_bash: true,
  command: "cd src && ls -la | grep foo && cat README.md > out.txt",
  parameters: {},
  enabled_bundles: ["universal", "python_uv"],
  cwd: "/workspace",
  workspace_root: "/workspace",
  home: "/home/dev",
};
event.parameters = { command: event.command };
writeFileSync(`${out}/event.json`, JSON.stringify(event));

function wall(args, input, env = {}) {
  const times = [];
  let last;
  for (let i = 0; i < runs; i++) {
    const start = performance.now();
    const r = spawnSync(process.execPath, args, { input, encoding: "utf8", env: { ...process.env, ...env } });
    times.push(performance.now() - start);
    if (r.status !== 0) throw new Error(r.stderr);
    last = r.stdout;
  }
  times.sort((a, b) => a - b);
  return {
    p50: Number(times[Math.floor(runs / 2)].toFixed(1)),
    p95: Number(times[Math.min(runs - 1, Math.floor(runs * 0.95))].toFixed(1)),
    last,
  };
}

const node = wall(["-e", "0"]);
// Today's hook on its fast path (a read-only tool: no files, no network), when the CLI is built
const cli = "../../../client/dist/tempa.js";
const readOnly = JSON.stringify({
  session_id: "bench",
  hook_event_name: "PreToolUse",
  tool_name: "Read",
  tool_input: { file_path: "README.md" },
  cwd: process.cwd(),
});
let fastPath;
try {
  statSync(cli);
  fastPath = wall([cli, "hook", "--harness", "claude-code"], readOnly, { TEMPA_HOME: "build/tempa-home" });
} catch {
  fastPath = undefined;
}
const hook = wall([`${out}/hook.mjs`], JSON.stringify(event));
const tierUp = wall([`${out}/hook.mjs`], JSON.stringify(event), { TIER_UP: "1" });
const warm = wall([`${out}/hook.mjs`], JSON.stringify(event), { WARM_RUNS: "500", TIER_UP: "1" });
const result = {
  node: process.version,
  platform: `${process.platform}/${process.arch}`,
  cpu: execFileSync("sysctl", ["-n", "machdep.cpu.brand_string"], { encoding: "utf8" }).trim(),
  runs,
  sizes,
  wall_ms_empty_node_process: { p50: node.p50, p95: node.p95 },
  wall_ms_todays_tempa_hook_fast_path: fastPath && { p50: fastPath.p50, p95: fastPath.p95 },
  wall_ms_hook_process_with_local_decision: { p50: hook.p50, p95: hook.p95 },
  added_by_local_evaluation_ms_p50: Number((hook.p50 - node.p50).toFixed(1)),
  wall_ms_with_default_wasm_tier_up: { p50: tierUp.p50, p95: tierUp.p95 },
  in_process: JSON.parse(hook.last),
  warm_decision_ms_p50_in_long_lived_process: JSON.parse(warm.last).timings_ms.warm_p50,
};
console.log(JSON.stringify(result, null, 1));
writeFileSync(`out/bench-node${process.versions.node.split(".")[0]}.json`, JSON.stringify(result, null, 1));

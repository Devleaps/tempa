// `tempa hook --harness copilot --bundle DIR --bundle-key KEY` (TEMPA-163, TEMPA-226): the Copilot cloud agent's
// preToolUse hook in an opted-in repo. No login, no network: the decision comes from the committed bundle and
// policy module, the way the server would take it. The bundle must carry the control plane's signature with the
// key the hooks file pins; it is read once per session (kept in the session's folder under ~/.tempa), so the agent
// cannot switch it mid-session. Edits to the bundle folder and the hooks, and shell commands that name them, are
// denied. Shell calls are decided by the module; read-only tools are allowed; MCP tools follow the bundle's
// allow_external_mcp (Tempa's MCP proxy does not run there); other tools are left to Copilot, as /v1/decide defers.
import { existsSync, readFileSync } from "node:fs";
import { dirname, isAbsolute, join, relative, resolve, sep } from "node:path";

import type { Context } from "../context.js";
import type { SigningKey } from "../discovery.js";
import { writeFileAtomic } from "../fsutil.js";
import type { Decision } from "../generated/index.js";
import type { HookOutput } from "../harness/adapter.js";
import { claudeTool } from "../harness/claude-code.js";
import type { CopilotPayload } from "../harness/copilot.js";
import { copilotPreToolUse, copilotRespond, copilotTools } from "../harness/copilot.js";
import type { NormalisedTool } from "../harness/tools.js";
import { commandLine, isReadOnly } from "../harness/tools.js";
import { FILE_KINDS, toolPaths } from "../hook/paths.js";
import { decideWithBytes } from "../policy/engine.js";
import { sha256Hex } from "../policy/modules.js";
import type { CloudAgentBundle } from "./bundle.js";
import { BUNDLE_DIR, HOOKS_FILE, parseBundle, verifyBundle } from "./bundle.js";

/** The bundle and its module; the module is undefined when it is missing or does not match the bundle's hash. */
export interface LoadedBundle {
  bundle: CloudAgentBundle;
  module: Uint8Array | undefined;
  /** The repo's top level: the bundle folder is `<root>/.github/tempa`. */
  root: string;
}

/** Where a session keeps the bundle it started with. */
export function sessionBundleDir(ctx: Context, sessionId: string): string {
  return join(ctx.tempaHome, "cloud-agent", sha256Hex(new TextEncoder().encode(sessionId)));
}

function readVerified(
  dir: string,
  key: SigningKey,
): { bundle: CloudAgentBundle; module: Uint8Array | undefined } {
  const text = readFileSync(join(dir, "bundle.json"), "utf8");
  const bundle = parseBundle(text);
  verifyBundle(bundle, key);
  let module: Uint8Array | undefined;
  try {
    const bytes = new Uint8Array(readFileSync(join(dir, "policy.wasm")));
    module = sha256Hex(bytes) === bundle.policies.wasm.sha256 ? bytes : undefined;
  } catch {
    module = undefined;
  }
  return { bundle, module };
}

/**
 * The session's bundle: the copy the session started with, else the repo's, verified against the pinned key and
 * kept for the rest of the session. Throws (the hook then fails closed, which denies) when the bundle is missing,
 * broken, unsigned, signed with another key or edited after signing: the repo opted in to guardrails.
 */
export function loadBundle(ctx: Context, dir: string, key: SigningKey, sessionId: string): LoadedBundle {
  const root = resolve(dir, "..", "..");
  const kept = sessionBundleDir(ctx, sessionId);
  if (existsSync(join(kept, "bundle.json"))) return { ...readVerified(kept, key), root };
  const loaded = readVerified(dir, key);
  try {
    writeFileAtomic(join(kept, "bundle.json"), readFileSync(join(dir, "bundle.json")), { dirMode: 0o700 });
    if (loaded.module) writeFileAtomic(join(kept, "policy.wasm"), loaded.module, { dirMode: 0o700 });
  } catch {
    // no home to keep it in: the next call reads the repo's again
  }
  return { ...loaded, root };
}

/** The paths the agent may not change: the bundle, every hook file, and the sessions' kept bundles. */
function guarded(ctx: Context, root: string): string[] {
  return [join(root, BUNDLE_DIR), join(root, dirname(HOOKS_FILE)), join(ctx.tempaHome, "cloud-agent")];
}

const within = (base: string, path: string): boolean => {
  const rel = relative(base, path);
  return rel === "" || (rel !== ".." && !rel.startsWith(`..${sep}`) && !isAbsolute(rel));
};

/** Why a call would change Tempa's own files in the repo; undefined when it does not touch them. */
function tamperReason(ctx: Context, tool: NormalisedTool, root: string, cwd: string): string | undefined {
  const protectedPaths = guarded(ctx, root);
  if (FILE_KINDS.has(tool.kind) && tool.kind !== "read" && tool.kind !== "search") {
    const paths = toolPaths(tool.name, (tool.input ?? {}) as Record<string, unknown>);
    if (paths.some((p) => protectedPaths.some((g) => within(g, resolve(cwd, p)))))
      return `Tempa: ${tool.name} may not change Tempa's guardrails (${BUNDLE_DIR}, ${dirname(HOOKS_FILE)}).`;
  }
  if (tool.kind === "shell") {
    const command = commandLine(tool.input?.command) ?? commandLine(tool.input?.cmd) ?? "";
    if ([BUNDLE_DIR, dirname(HOOKS_FILE), ".tempa/cloud-agent"].some((p) => command.includes(p)))
      return `Tempa: shell commands may not touch Tempa's guardrails (${BUNDLE_DIR}, ${dirname(HOOKS_FILE)}).`;
  }
  return undefined;
}

function offlineDecision(bundle: CloudAgentBundle, why: string): Decision {
  const decision = bundle.offline.default_decision;
  return {
    decision,
    reason: `the policy module could not decide (${why}); the bundle's offline default is ${decision}`,
    guidance: null,
    policy_ids: ["tempa/offline"],
    bundle_version: bundle.profile_version,
  };
}

export async function handleCloudAgentHook(
  ctx: Context,
  payload: CopilotPayload,
  loaded: LoadedBundle,
): Promise<HookOutput> {
  const { hook, shape } = payload;
  if (hook.hook_event_name !== "PreToolUse") return undefined;
  const { bundle } = loaded;
  const tools = copilotTools(shape);
  const tool = claudeTool(hook, tools);
  const tamper = tamperReason(ctx, tool, loaded.root, hook.cwd);
  if (tamper) return copilotPreToolUse(shape, "deny", tamper);
  if (isReadOnly(tools, tool)) return copilotPreToolUse(shape, "allow", `Tempa: ${tool.name} is read-only`);
  if (tool.kind === "mcp") {
    if (bundle.policies.allow_external_mcp) return undefined;
    return copilotPreToolUse(
      shape,
      "deny",
      `Tempa: MCP server '${tool.mcp?.server ?? tool.name}' is not allowed by ${bundle.tenant.name}'s profile, and Tempa's MCP proxy does not run in the cloud agent.`,
    );
  }
  if (tool.kind !== "shell") return undefined;

  if (!loaded.module)
    return copilotRespond(shape, offlineDecision(bundle, "policy.wasm missing or changed"), "tool.pre");
  const result = await decideWithBytes(loaded.module, {
    wasm: bundle.policies.wasm,
    event: {
      session_id: hook.session_id,
      source_client: "claude-code",
      tool_name: "Bash",
      command: commandLine(tool.input.command) ?? commandLine(tool.input.cmd) ?? null,
      parameters: {},
      enabled_bundles: bundle.policies.bundles,
      workspace_root: hook.cwd,
      cwd: hook.cwd,
      home: null,
    },
    default_decision: bundle.policies.default_decision,
    bundle_version: bundle.profile_version,
  });
  // No server to ask for PyPI data (`uv add`): the local answer is the server's when PyPI cannot be reached.
  const decision = result.ok ? result.decision : offlineDecision(bundle, result.fallback);
  return copilotRespond(shape, decision, "tool.pre");
}

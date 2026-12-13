// Every harness Tempa knows, with its adapter once it is implemented. `tempa hook --harness <id>` dispatches
// through here. Keyed by the event schema's Harness enum, so a new harness in the schema must be added here.
import { handleClaudeCodeHook } from "../hook/handler.js";
import { antigravityRenderer } from "../render/antigravity.js";
import { claudeCodeRenderer } from "../render/claude-code.js";
import { codexRenderer } from "../render/codex.js";
import { copilotRenderer } from "../render/copilot.js";
import { geminiRenderer } from "../render/gemini.js";
import type { HarnessAdapter, HarnessDescriptor, HarnessId } from "./adapter.js";
import type { AntigravityPayload } from "./antigravity.js";
import {
  antigravityFailure,
  antigravityRespond,
  handleAntigravityHook,
  parseAntigravityPayload,
} from "./antigravity.js";
import { CAPABILITIES } from "./adapter.js";
import type { HookPayload } from "./claude-code.js";
import { isKnownEvent, parsePayload, respond, toEvent } from "./claude-code.js";
import { codexRespond, handleCodexHook, parseCodexPayload } from "./codex.js";
import type { CopilotPayload } from "./copilot.js";
import {
  copilotRespond,
  copilotTools,
  handleCopilotHook,
  isCopilotPayload,
  isHandledCopilotEvent,
  parseCopilotPayload,
} from "./copilot.js";
import { DEGRADE_RULES } from "./degrade.js";
import { geminiRespond, handleGeminiHook, parseGeminiPayload } from "./gemini.js";
import { ANTIGRAVITY, CLAUDE_CODE, CODEX, COPILOT, GEMINI_CLI } from "./matrices.js";
import { ANTIGRAVITY_TOOLS, CODEX_TOOLS, GEMINI_CLI_TOOLS } from "./tools.js";

export const claudeCodeAdapter: HarnessAdapter<HookPayload> = {
  descriptor: CLAUDE_CODE,
  parsePayload,
  hookEvent: (payload) => payload.hook_event_name,
  toEvent: (payload, ctx) => (isKnownEvent(payload.hook_event_name) ? toEvent(payload, ctx) : undefined),
  respond,
  // Copilot also runs hooks from `.claude/settings*.json`: such a run answers as Copilot, once (TEMPA-161).
  handle: (ctx, payload) =>
    isCopilotPayload(payload)
      ? handleCopilotHook(ctx, parseCopilotPayload(JSON.stringify(payload)))
      : handleClaudeCodeHook(ctx, payload),
  renderer: claudeCodeRenderer,
};

/**
 * GitHub Copilot, CLI and VS Code (TEMPA-160). Session start renders Copilot's own layout (`.github/instructions`,
 * `.github/skills`, `.github/agents`; TEMPA-162).
 */
export const copilotAdapter: HarnessAdapter<CopilotPayload> = {
  descriptor: COPILOT,
  parsePayload: parseCopilotPayload,
  hookEvent: (payload) => payload.hook.hook_event_name,
  toEvent: (payload, ctx) =>
    isHandledCopilotEvent(payload) ? toEvent(payload.hook, ctx, copilotTools(payload.shape)) : undefined,
  respond: (decision, on) => copilotRespond("camel", decision, on),
  handle: handleCopilotHook,
  renderer: copilotRenderer,
};

/**
 * OpenAI Codex, CLI and IDE extension (TEMPA-142). Its payload is Claude Code's shape with Codex's tool names;
 * its output has no allow and no ask (see codex.ts).
 */
export const codexAdapter: HarnessAdapter<HookPayload> = {
  descriptor: CODEX,
  parsePayload: parseCodexPayload,
  hookEvent: (payload) => payload.hook_event_name,
  toEvent: (payload, ctx) =>
    isKnownEvent(payload.hook_event_name) ? toEvent(payload, ctx, CODEX_TOOLS) : undefined,
  respond: codexRespond,
  handle: handleCodexHook,
  renderer: codexRenderer,
};

/**
 * Gemini CLI (TEMPA-152). Its payload is Claude Code's shape under Gemini's event names (BeforeTool, AfterTool,
 * BeforeAgent, AfterAgent), with Gemini's tool names; its output is a top-level `decision` (see gemini.ts).
 */
export const geminiAdapter: HarnessAdapter<HookPayload> = {
  descriptor: GEMINI_CLI,
  parsePayload: parseGeminiPayload,
  hookEvent: (payload) => payload.hook_event_name,
  toEvent: (payload, ctx) =>
    isKnownEvent(payload.hook_event_name) ? toEvent(payload, ctx, GEMINI_CLI_TOOLS) : undefined,
  respond: geminiRespond,
  handle: handleGeminiHook,
  renderer: geminiRenderer,
};

/**
 * Google Antigravity: the `agy` CLI, the App and the IDE (TEMPA-178). Its camelCase payload names no event, so the
 * hook line passes `--event`; every answer is JSON with exit 0, also on Tempa's own errors (see antigravity.ts).
 * Session start renders `.agents/rules`, `.agents/skills` and `.agents/agents` (TEMPA-180).
 */
export const antigravityAdapter: HarnessAdapter<AntigravityPayload> = {
  descriptor: ANTIGRAVITY,
  parsePayload: parseAntigravityPayload,
  hookEvent: (payload) => payload.hook_event_name,
  toEvent: (payload, ctx) =>
    isKnownEvent(payload.hook_event_name) ? toEvent(payload, ctx, ANTIGRAVITY_TOOLS) : undefined,
  respond: antigravityRespond,
  handle: handleAntigravityHook,
  fail: antigravityFailure,
  renderer: antigravityRenderer,
};

export interface HarnessEntry {
  descriptor: HarnessDescriptor;
  /** Unset while the harness is planned. */
  adapter?: HarnessAdapter;
}

export const HARNESSES: Record<HarnessId, HarnessEntry> = {
  "claude-code": { descriptor: CLAUDE_CODE, adapter: claudeCodeAdapter },
  codex: { descriptor: CODEX, adapter: codexAdapter },
  "gemini-cli": { descriptor: GEMINI_CLI, adapter: geminiAdapter },
  copilot: { descriptor: COPILOT, adapter: copilotAdapter },
  antigravity: { descriptor: ANTIGRAVITY, adapter: antigravityAdapter },
};

export function harnessIds(): HarnessId[] {
  return Object.keys(HARNESSES) as HarnessId[];
}

export function lookupHarness(id: string): HarnessEntry | undefined {
  return Object.hasOwn(HARNESSES, id) ? HARNESSES[id as HarnessId] : undefined;
}

export function supportedHarnessIds(): HarnessId[] {
  return harnessIds().filter((id) => HARNESSES[id].adapter);
}

/** Thrown for a known harness that has no adapter yet; the hook fails closed with this message. */
export class HarnessNotSupported extends Error {
  constructor(descriptor: HarnessDescriptor) {
    super(
      `${descriptor.name} is not supported yet (${descriptor.epic}); supported: ${supportedHarnessIds().join(", ")}`,
    );
  }
}

const FAIL_MODES: Record<HarnessDescriptor["failMode"], string> = {
  closed: "closed",
  open: "open",
  "open-on-timeout": "open on timeout",
};

/**
 * The capability matrices and degrade rules as JSON for the control plane, which shows the coverage per harness
 * (TEMPA-139). Committed as api/tempa_api/harnesses.json; a test keeps the file in line with this.
 */
export function harnessMatricesJson(): string {
  const body = {
    $comment:
      "Generated from client/src/harness/matrices.ts and degrade.ts. Do not edit: run " +
      "`TEMPA_WRITE_HARNESSES=1 pnpm --filter @devleaps/tempa test harness` (docs/harnesses.md).",
    capabilities: CAPABILITIES,
    harnesses: Object.values(HARNESSES).map(({ descriptor: d }) => ({
      id: d.id,
      name: d.name,
      support: d.support,
      epic: d.epic,
      fail_mode: d.failMode,
      capabilities: d.capabilities,
    })),
    degrade_rules: DEGRADE_RULES,
  };
  return `${JSON.stringify(body, null, 2)}\n`;
}

/** The capability matrix as the markdown table in docs/harnesses.md (a test keeps the two in line). */
export function capabilityTable(): string {
  const entries = Object.values(HARNESSES).map((e) => e.descriptor);
  const row = (cells: string[]) => `| ${cells.join(" | ")} |`;
  const lines = [
    row(["Capability", ...entries.map((d) => `${d.name} (\`${d.id}\`)`)]),
    row(["---", ...entries.map(() => "---")]),
    ...CAPABILITIES.map((capability) =>
      row([
        `\`${capability}\``,
        ...entries.map((d) => {
          const support = d.capabilities[capability];
          return support.level === "degraded" ? `degraded: \`${support.rule}\`` : support.level;
        }),
      ]),
    ),
    row(["hook failure", ...entries.map((d) => `fails ${FAIL_MODES[d.failMode]}`)]),
    row(["status", ...entries.map((d) => `${d.support} (${d.epic})`)]),
  ];
  return lines.join("\n");
}

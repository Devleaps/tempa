// Tempa's Node launcher, for the harnesses whose hooks run one command line on every OS (TEMPA-151, TEMPA-177): the
// Gemini CLI runs a hook's `command` through bash on macOS and Linux and through PowerShell on Windows, and
// Antigravity runs it through `sh -c`, through PowerShell or cmd.exe on Windows, or splits and `exec`s it without a
// shell (its ACP server). So the command cannot call a shell script or a .cmd directly: it runs `node <this file>`,
// and this hands over to the platform's launcher next to it: tempa-launch (POSIX sh) or tempa-launch.ps1 (Windows
// PowerShell). Those find the standalone binary or Node 20+ with the CLI, and explain and fail closed when they
// cannot (see tempa-launch).
//
// stdin, stdout and stderr pass straight through, and so does the exit code, with these exceptions for a hook call:
// - A hook that ends any other way than 0 or 2 (the launcher missing, a crash, a signal): an event that cannot stop
//   anything (Stop, SessionStart, AfterTool, ...) gets exit 0 with a note on stderr, since exit 2 would, for example,
//   make Gemini retry the turn. A gate (BeforeTool, BeforeAgent) gets the answer tempa already wrote on stdout, or
//   exit 2 with the reason on stderr, which Gemini reads as a deny; Gemini would read exit 1 as an allow.
// - Antigravity (`--harness antigravity --event <Event>`): its docs say a non-zero exit is logged and ignored (fail
//   open); `agy -p` 1.5.2 blocks the call instead, but tells the model only that the hook failed (TEMPA-185). So a
//   hook that does not end with 0 and an answer is answered here, with exit 0: the answer tempa already wrote, else a
//   PreToolUse `deny` with the reason, a PreInvocation `terminate` with an error message for the developer, a
//   message for the agent at SessionStart, and `{}` (no objection) on an event that cannot stop anything.
// The hook's stdin is read first and its answer collected, so nothing half-written reaches the harness.
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const [command, argv] =
  process.platform === "win32"
    ? [
        "powershell.exe",
        [
          "-NoLogo",
          "-NoProfile",
          "-NonInteractive",
          "-ExecutionPolicy",
          "Bypass",
          "-File",
          join(here, "tempa-launch.ps1"),
          ...args,
        ],
      ]
    : ["/bin/sh", [join(here, "tempa-launch"), ...args]];

/**
 * The hook events that cannot stop anything, as each harness names them; every other event is a gate. tempa-launch
 * and tempa-launch.ps1 keep the same list (test/launcher-crash.test.ts holds them to it).
 */
const NON_GATES = new Set([
  "SessionStart",
  "SessionEnd",
  "PostToolUse",
  "PostToolUseFailure",
  "Stop",
  "SubagentStop",
  "Notification",
  "PreCompact",
  "AfterTool",
  "AfterAgent",
  "PostInvocation",
  "sessionStart",
  "sessionEnd",
  "postToolUse",
  "agentStop",
  "subagentStop",
  "errorOccurred",
]);

/** `--name value` or `--name=value`. */
function option(name) {
  for (let i = 0; i < args.length; i++) {
    if (args[i] === `--${name}`) return args[i + 1];
    if (args[i]?.startsWith(`--${name}=`)) return args[i].slice(name.length + 3);
  }
  return undefined;
}

/** Whether the hook event can stop something: `--event`, else the input's hook_event_name; unknown is a gate. */
function isGate(input) {
  const named = option("event");
  if (named !== undefined) return !NON_GATES.has(named);
  try {
    const event = JSON.parse(input.toString("utf8"))?.hook_event_name;
    return !(typeof event === "string" && NON_GATES.has(event));
  } catch {
    return true;
  }
}

/** tempa's answer on stdout, when it wrote one: a complete JSON object. */
function answerOf(stdout) {
  const text = stdout ? stdout.toString("utf8").trim() : "";
  if (!text.startsWith("{")) return undefined;
  try {
    const value = JSON.parse(text);
    return value && typeof value === "object" && !Array.isArray(value) ? text : undefined;
  } catch {
    return undefined;
  }
}

/** What Antigravity reads from a hook that could not answer, per event (antigravity.google/docs/hooks). */
function antigravityFailure(event, reason) {
  const text = /^Tempa\b/.test(reason) ? reason : `Tempa: ${reason}`;
  switch (event) {
    case "PreInvocation":
      return { injectSteps: [{ errorMessage: { userMessage: text } }], terminationBehavior: "terminate" };
    case "SessionStart":
      return {
        injectSteps: [
          {
            systemMessage: {
              systemMessage: `${text} Tool calls and prompts are blocked until it is fixed; tell the developer how to fix it.`,
            },
          },
        ],
      };
    case "PostToolUse":
    case "PostInvocation":
    case "Stop":
      return {};
    default:
      // PreToolUse, and an event the hook line does not name: block.
      return { decision: "deny", reason: text };
  }
}

function readStdin() {
  try {
    return readFileSync(0);
  } catch {
    return Buffer.alloc(0);
  }
}

/** Why the launcher did not end with 0, for the notes on stderr. */
function failure(result) {
  if (result.error) return `cannot start ${command} (${result.error.message})`;
  if (result.status === null) return `tempa-launch was stopped by ${result.signal}`;
  return `tempa-launch exited with status ${result.status}`;
}

const hook = args[0] === "hook";
const harness = hook ? option("harness") : undefined;

if (harness === "antigravity") {
  const input = readStdin();
  const result = spawnSync(command, argv, {
    input,
    stdio: ["pipe", "pipe", "pipe"],
    windowsHide: true,
    maxBuffer: 64 * 1024 * 1024,
  });
  const stderr = result.stderr ? result.stderr.toString("utf8") : "";
  if (stderr) process.stderr.write(stderr);
  const answer = answerOf(result.stdout);
  const ok = !result.error && result.status === 0;
  if (answer !== undefined) {
    if (!ok)
      process.stderr.write(`tempa-launch.mjs: ${failure(result)} after answering; passing its answer on\n`);
    process.stdout.write(`${answer}\n`);
    process.exit(0);
  }
  // Antigravity wants JSON for every answer: without tempa's, it gets the one for a hook that could not answer
  // (`{}` after the fact, a warning at SessionStart, a block on a gate).
  const why = ok ? "tempa-launch gave no answer" : failure(result);
  // The launcher's explanation (Node missing, the CLI not found) or tempa's own is the last such line on stderr.
  const explained = stderr
    .split(/\r?\n/)
    .reverse()
    .map((line) => /^tempa(?:-launch)?: (.+)$/.exec(line.trim())?.[1])
    .find((line) => line !== undefined);
  const reason = explained ?? `${why}; blocking (fail closed)`;
  process.stderr.write(`tempa-launch.mjs: ${why}; answering Antigravity for it (fail closed)\n`);
  process.stdout.write(`${JSON.stringify(antigravityFailure(option("event"), reason))}\n`);
  process.exit(0);
}

if (!hook) {
  const result = spawnSync(command, argv, { stdio: "inherit", windowsHide: true });
  if (result.error || result.status === null) {
    const why = result.error ? result.error.message : `stopped by ${result.signal}`;
    process.stderr.write(`tempa-launch.mjs: cannot start ${command} (${why})\n`);
    process.exit(127);
  }
  process.exit(result.status);
}

const input = readStdin();
const result = spawnSync(command, argv, {
  input,
  stdio: ["pipe", "pipe", "inherit"],
  windowsHide: true,
  maxBuffer: 64 * 1024 * 1024,
});
if (!result.error && (result.status === 0 || result.status === 2)) {
  if (result.stdout) process.stdout.write(result.stdout);
  process.exit(result.status);
}
const why = failure(result);
if (!isGate(input)) {
  if (result.stdout) process.stdout.write(result.stdout);
  process.stderr.write(`tempa-launch.mjs: ${why}; not blocking this event, which cannot stop anything\n`);
  process.exit(0);
}
const answer = answerOf(result.stdout);
if (answer !== undefined) {
  process.stderr.write(`tempa-launch.mjs: ${why} after answering; passing its answer on\n`);
  process.stdout.write(`${answer}\n`);
  process.exit(0);
}
process.stderr.write(`tempa-launch.mjs: ${why}; blocking (fail closed)\n`);
process.exit(2);

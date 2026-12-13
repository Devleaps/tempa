import { run } from "./cli.js";
import { createContext } from "./context.js";
import { endProcess } from "./exit.js";

// No top-level await: the standalone binary (TEMPA-112) bundles this file as CommonJS.
async function main(argv: string[]): Promise<void> {
  const endWhenDone = argv[0] === "hook" || argv[0] === "mcp";
  let code: number;
  try {
    code = await run(argv, createContext());
  } catch (err) {
    // Exit 2, never 1: for a hook, 1 is a non-blocking error and would let the tool call through.
    process.stderr.write(`tempa: ${(err as Error).stack ?? String(err)}\n`);
    code = 2;
  }
  if (endWhenDone) {
    // A hook answers once and leaves, and mcp ends with stdin: never let a timer or socket keep them alive, and
    // never process.exit() with work in flight (it crashes Node on Windows; see exit.ts).
    await endProcess(code);
    return;
  }
  process.exitCode = code;
}

void main(process.argv.slice(2));

// A tiny argument parser: positionals, `--flag value`, `--flag=value` and boolean flags.

export interface ParsedArgs {
  positionals: string[];
  options: Record<string, string | true>;
}

export class UsageError extends Error {}

/** `valued` lists the options that take a value; anything else starting with `--` is boolean. */
export function parseArgs(argv: string[], valued: readonly string[] = []): ParsedArgs {
  const positionals: string[] = [];
  const options: Record<string, string | true> = {};
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i] as string;
    if (arg === "--") {
      positionals.push(...argv.slice(i + 1));
      break;
    }
    if (!arg.startsWith("--")) {
      positionals.push(arg);
      continue;
    }
    const eq = arg.indexOf("=");
    const name = arg.slice(2, eq === -1 ? undefined : eq);
    if (eq !== -1) {
      options[name] = arg.slice(eq + 1);
    } else if (valued.includes(name)) {
      const value = argv[i + 1];
      if (value === undefined || value.startsWith("--")) throw new UsageError(`--${name} needs a value`);
      options[name] = value;
      i++;
    } else {
      options[name] = true;
    }
  }
  return { positionals, options };
}

export function stringOption(args: ParsedArgs, name: string): string | undefined {
  const value = args.options[name];
  if (value === true) throw new UsageError(`--${name} needs a value`);
  return value;
}

export function rejectUnknown(args: ParsedArgs, known: readonly string[]): void {
  const unknown = Object.keys(args.options).filter((k) => !known.includes(k));
  if (unknown.length) throw new UsageError(`Unknown option: --${unknown[0]}`);
}

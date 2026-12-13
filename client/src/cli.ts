import { UsageError, parseArgs } from "./args.js";
import type { ParsedArgs } from "./args.js";
import { AuthError } from "./auth.js";
import { attest } from "./commands/attest.js";
import { audit } from "./commands/audit.js";
import { config } from "./commands/config.js";
import { copilot } from "./commands/copilot.js";
import { doctor } from "./commands/doctor.js";
import { hook } from "./commands/hook.js";
import { library } from "./commands/library.js";
import { lockdown } from "./commands/lockdown.js";
import { login } from "./commands/login.js";
import { clean } from "./commands/clean.js";
import { logout } from "./commands/logout.js";
import { mcp } from "./commands/mcp.js";
import { otelEnv } from "./commands/otel-env.js";
import { otelHeaders } from "./commands/otel-headers.js";
import { policy } from "./commands/policy.js";
import { trail } from "./commands/trail.js";
import { profile } from "./commands/profile.js";
import { setup } from "./commands/setup.js";
import { status } from "./commands/status.js";
import { sync } from "./commands/sync.js";
import { work } from "./commands/work.js";
import { ConfigError } from "./config.js";
import type { Context } from "./context.js";
import { DiscoveryError } from "./discovery.js";
import { HttpError, NetworkError } from "./http.js";
import { SignatureError } from "./signature.js";
import { NoProfileError } from "./sync.js";
import { VERSION } from "./version.js";

export type { Io } from "./context.js";

const USAGE = `tempa ${VERSION}

Usage: tempa <command> [options]

Commands:
  login [--endpoint URL] [--tenant ID] [--default]
                               Connect this device to a Tempa control plane (one login per endpoint
                               and tenant; --default makes the endpoint the default one)
  status [--offline]           Show every endpoint and, per tenant, the user, device and login state
  sync [--repo PATH] [--endpoint URL] [--tenant ID] [--harness claude-code|copilot]
                               Fetch, verify, cache and render the profile for a repo (the flags pin
                               the repo to that login; --harness picks the layout, default claude-code)
  profile [--repo PATH|URL] [--json] [--offline]
                               Show what your agent gets in a repo and why: team, standards, skills,
                               guardrails, MCP servers, telemetry, fail mode (--offline: the cached one)
  setup [--yes] [--harness ID] Find the coding harnesses on this machine, show what Tempa supports in
                               each and the commands that install its plugin (--yes runs them)
  doctor [--repo PATH]         Check the setup, per harness; every failure comes with a fix
  work [start REF [--title T] | stop | step STEP]
                               Show or set the issue you work on in this repo
  attest [--no-training | --withdraw]
                               Record that model training is off for your Claude account, or show the
                               account Tempa saw last (tempa.devleaps.nl/docs/accounts)
  audit verify FILE [--strict] [--head HASH]
                               Check an audit log export (JSONL or CSV) offline: every row's hash and
                               the chain between rows (--strict: complete from the start)
  policy parse|check [--repo PATH] COMMAND
                               Show how this device's local policy evaluation reads a shell command
                               (parse) or decides it from the cached profile (check), without running it
  copilot cloud-agent enable [--repo PATH] [--base BRANCH] [--branch NAME] [--cli PATH] [--no-push]
                               Open a pull request that adds Tempa's guardrails for the GitHub Copilot
                               cloud agent to this repo (a hook and an offline policy bundle); a person
                               merges it
  hook --harness claude-code   Answer a Claude Code hook (JSON on stdin)
  mcp [--harness ID]           Local MCP server for Claude Code or Copilot (stdio)
  otel-headers [--harness ID]  OTLP auth headers (Claude Code's otelHeadersHelper, Copilot's headersProvider)
  otel-env --harness copilot [--pid ID]
                               OpenTelemetry environment for a Copilot session (export lines)
  config validate|diff [DIR] [--endpoint URL] [--tenant ID]
                               Validate a config folder, or show what changes against live (CI:
                               TEMPA_CONFIG_TOKEN; exit 0 ok, 1 invalid, 2 usage, 3 Tempa unreachable)
  config push [DIR] [--draft] [--title T] [--endpoint URL] [--tenant ID]
                               Upload a config folder and publish it (--draft: leave a draft to review)
  config token create --name NAME [--days N] | token list | token revoke ID
                               Platform owners: config tokens for CI (shown once)
  library publish DIR [--endpoint URL] [--visibility public|private] [--forbid a,b]
                               Operators: publish a library pack (TEMPA_OPERATOR_TOKEN)
  library publish --partner DIR [--endpoint URL] [--tenant ID] [--visibility partner_clients|private]
                               Partner admins: publish your partner tenant's pack for its clients (your login)
  lockdown claude-code --tempa-path PATH [--out DIR] [--strict-marketplaces] [--org-uuid UUID,...]
                               Admins: write Claude Code's lock-down pack (managed settings: the plugin
                               force-enabled, managed hooks only, telemetry; plist and .reg forms) into DIR
  lockdown copilot --tempa-path PATH [--out DIR] [--strict-marketplaces] [--only-tempa-mcp]
                               Admins: write GitHub Copilot's lock-down pack (managed settings, policy
                               hooks, MDM forms) into DIR to deploy; touches no managed settings
  lockdown codex|gemini --tempa-path PATH [--tempa-path-windows PATH] [--out DIR] [--only-tempa-mcp]
                               Admins: the same for Codex (requirements.toml) or the Gemini CLI (system
                               settings, admin policies; --strict-extensions)
  lockdown antigravity --tempa-path PATH [--tempa-path-windows PATH] [--out DIR] [--allow-mcp ID=URL,...]
                               Admins: Antigravity's hook group, deny entries and the per-user merge an
                               MDM runs; the Gemini Enterprise MCP allowlist
  logout [--endpoint URL] [--tenant ID]
                               Forget this device's tokens and cached profiles (of one endpoint or tenant)
  clean [--repo PATH] [--all] [--dry-run]
                               Remove what Tempa rendered into this repo (--all: every repo it rendered
                               into, and its keys and backup of Claude Code's settings.json) and its
                               .git/info/exclude blocks; files you changed are kept
  --version                    Print the version
  help                         Show this help`;

type Command = (ctx: Context, args: ParsedArgs) => Promise<number>;

interface CommandSpec {
  run: Command;
  /** Options that take a value. */
  valued?: readonly string[];
}

const COMMANDS: Record<string, CommandSpec> = {
  login: { run: login, valued: ["endpoint", "tenant"] },
  status: { run: status },
  logout: { run: logout, valued: ["endpoint", "tenant"] },
  clean: { run: clean, valued: ["repo"] },
  sync: { run: sync, valued: ["repo", "endpoint", "tenant", "harness"] },
  profile: { run: profile, valued: ["repo"] },
  hook: { run: hook, valued: ["harness", "event", "bundle", "bundle-key"] },
  copilot: { run: copilot, valued: ["repo", "base", "branch", "cli"] },
  mcp: { run: mcp, valued: ["harness"] },
  doctor: { run: doctor, valued: ["repo"] },
  setup: { run: setup, valued: ["harness"] },
  work: { run: work, valued: ["title", "repo"] },
  attest: { run: attest },
  audit: { run: audit, valued: ["head"] },
  policy: { run: policy, valued: ["repo"] },
  trail: { run: trail },
  "otel-headers": { run: otelHeaders, valued: ["harness"] },
  "otel-env": { run: otelEnv, valued: ["harness", "pid"] },
  library: { run: library, valued: ["endpoint", "visibility", "forbid", "tenant"] },
  config: { run: config, valued: ["endpoint", "tenant", "title", "name", "days"] },
  lockdown: {
    run: lockdown,
    valued: ["tempa-path", "tempa-path-windows", "otel-endpoint", "out", "allow-mcp", "org-uuid"],
  },
};

export async function run(argv: string[], ctx: Context): Promise<number> {
  const [command, ...rest] = argv;
  if (command === "--version" || command === "-v" || command === "version") {
    ctx.io.stdout(VERSION);
    return 0;
  }
  if (command === undefined || command === "help" || command === "--help" || command === "-h") {
    ctx.io.stdout(USAGE);
    return 0;
  }
  const spec = COMMANDS[command];
  if (!spec) {
    ctx.io.stderr(`Unknown command: ${command}\n\n${USAGE}`);
    return 2;
  }
  try {
    return await spec.run(ctx, parseArgs(rest, spec.valued));
  } catch (err) {
    if (err instanceof UsageError) {
      ctx.io.stderr(`${err.message}\n\n${USAGE}`);
      return 2;
    }
    if (
      err instanceof AuthError ||
      err instanceof ConfigError ||
      err instanceof DiscoveryError ||
      err instanceof NetworkError ||
      err instanceof HttpError ||
      err instanceof SignatureError ||
      err instanceof NoProfileError
    ) {
      ctx.io.stderr(`tempa: ${err.message}`);
      return 1;
    }
    throw err;
  }
}

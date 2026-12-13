/**
 * The Get started page: how a developer installs Tempa in each coding harness, logs in and checks it works.
 * The wording follows docs/install.md; the install commands are the ones `tempa setup` prints
 * (`api/tempa_api/harness_setup.json`) and the support level is the capability matrix's (`HARNESSES`), both
 * checked by a test, so the page never promises more than the product does. Pure, so it is tested without React.
 */
import { HARNESSES } from "./product";

type HarnessId = (typeof HARNESSES)[number]["id"];

export interface HarnessGuide {
  id: HarnessId;
  name: string;
  /** False while the capability matrix has the harness as planned: no commands are shown then. */
  supported: boolean;
  /** What to have first. Text with `code` in backticks. */
  prerequisites: string[];
  /** The harness's plugin repository on GitHub. */
  repository: string;
  /** Run in a terminal, in this order. */
  install: string[];
  /** What else the install needs or offers. Text with `code` in backticks. */
  installNotes: string[];
  /** The login command without a tenant; `--tenant <id>` is added for a tenant other than the sign-in's. */
  login: string;
  /** Where the login runs ("in Claude Code", "in a terminal"). */
  loginWhere: string;
  /** Text with `code` in backticks: how to tell it works in this harness. */
  check: string[];
  /** The section of the full install guide (the public docs, TEMPA-104). */
  docs: string;
}

/** Full docs on the same host: the public docs route serves docs/install.md (TEMPA-104). */
export const INSTALL_DOCS = "/docs/install";

/**
 * The plugin repositories on GitHub that are still private. Claude Code's and Copilot's are public since TEMPA-110;
 * Codex, Gemini CLI and Antigravity install from the monorepo until they have repositories of their own.
 */
export const PRIVATE_PLUGIN_REPOS: readonly string[] = ["Devleaps/tempa"];

const NODE = "Node.js 20 or newer (`node -v`).";
const ACCOUNT = "An account on your company's Tempa tenant: you have one, since you are signed in here.";
const GIT_CREDENTIAL = "A git credential that needs no prompt: `gh auth login`, then `gh auth setup-git`.";

const GUIDES: Omit<HarnessGuide, "name" | "supported">[] = [
  {
    id: "claude-code",
    prerequisites: ["Claude Code 2.1.295 or newer (`claude --version`).", NODE, ACCOUNT],
    repository: "Devleaps/tempa-claude-code",
    install: [
      "claude plugin marketplace add Devleaps/tempa-claude-code",
      "claude plugin install tempa@devleaps",
    ],
    installNotes: [
      "Or inside Claude Code: `/plugin marketplace add Devleaps/tempa-claude-code`, then `/plugin install tempa@devleaps`.",
      "The plugin carries the `tempa` CLI, so there is nothing to install with npm. Without a GitHub SSH key also `export CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` before the install.",
    ],
    login: "/tempa:login",
    loginWhere: "in Claude Code",
    check: [
      "Start a new session (or `/clear`) in a repo: the first message from Tempa tells you which profile applies.",
      "For `tempa status` and `tempa doctor` in a terminal, run `/tempa:install-cli` once: it puts a `tempa` command in `~/.local/bin`. Or ask Claude to run `tempa-launch doctor`.",
    ],
    docs: INSTALL_DOCS,
  },
  {
    id: "copilot",
    prerequisites: [
      "The GitHub Copilot CLI 1.0 or newer (`copilot --version`). An older CLI such as 0.0.400 runs neither Tempa's hooks nor its MCP server: update it first (`copilot update`, or `brew upgrade copilot-cli`).",
      "A Copilot plan that includes the Copilot CLI.",
      NODE,
      ACCOUNT,
    ],
    repository: "Devleaps/tempa-copilot",
    install: [
      "copilot plugin marketplace add Devleaps/tempa-copilot",
      "copilot plugin install tempa@devleaps",
    ],
    installNotes: [
      'One install serves the Copilot CLI and VS Code: VS Code picks up plugins installed with the Copilot CLI (with `"chat.plugins.enabled": true` in your user settings).',
    ],
    login: "~/.copilot/installed-plugins/devleaps/tempa/bin/tempa-launch login",
    loginWhere: "in a terminal (there are no `/tempa:` commands in Copilot yet)",
    check: [
      "Start `copilot` in a repo: the session start syncs and renders the profile, and every tool call goes through Tempa's guardrails.",
      "For `tempa` in your terminal, copy the wrapper once: `install -m 755 ~/.copilot/installed-plugins/devleaps/tempa/scripts/tempa ~/.local/bin/tempa`.",
    ],
    docs: `${INSTALL_DOCS}#github-copilot`,
  },
  {
    id: "codex",
    prerequisites: ["The Codex CLI (checked with 0.157.1).", NODE, ACCOUNT],
    repository: "Devleaps/tempa",
    install: ["codex plugin marketplace add Devleaps/tempa", "codex plugin add tempa@devleaps"],
    installNotes: [
      "Or, in Codex, open `/plugins`, choose the Devleaps marketplace and install Tempa.",
      "Trust the hooks: Codex does not run hooks until you have reviewed and trusted them. Run `/hooks` in Codex and trust Tempa's; until then Tempa's guardrails do not run.",
    ],
    login: '"$(ls -d ~/.codex/plugins/cache/devleaps/tempa/*/ | sort -V | tail -n 1)bin/tempa-launch" login',
    loginWhere: "in a terminal",
    check: [
      "Start Codex in a repo: the session start renders the profile into `AGENTS.md`, `.agents/skills` and `.codex/agents`, kept out of git.",
      'For `tempa` in your terminal, copy the wrapper once: `install -m 755 "$(ls -d ~/.codex/plugins/cache/devleaps/tempa/*/ | sort -V | tail -n 1)scripts/tempa" ~/.local/bin/tempa`. `tempa doctor` names the Tempa hooks Codex has no trust for yet.',
    ],
    docs: `${INSTALL_DOCS}#codex`,
  },
  {
    id: "gemini-cli",
    prerequisites: [
      "The Gemini CLI; from v0.36.0 Tempa can ask for a confirmation, an older version gets a deny that says how to go on.",
      NODE,
      ACCOUNT,
    ],
    repository: "Devleaps/tempa",
    install: [
      "gemini extensions install https://github.com/Devleaps/tempa --ref plugin-release-gemini-cli --consent",
    ],
    installNotes: [
      "Gemini has no marketplace file: the extension is installed from git (`GITHUB_TOKEN` in the environment works as well as `gh auth setup-git`). Install with `--auto-update` to have Gemini update it.",
    ],
    login: "node ~/.gemini/extensions/tempa/bin/tempa-launch.mjs login",
    loginWhere: "in a terminal",
    check: [
      "`gemini extensions list` shows Tempa enabled; Gemini asks for no trust step for an extension's hooks.",
      "Start `gemini` in a repo: the session start renders the profile into `GEMINI.md` and `.gemini/`, kept out of git.",
    ],
    docs: `${INSTALL_DOCS}#gemini-cli`,
  },
  {
    id: "antigravity",
    prerequisites: [
      "The `agy` CLI (checked with 1.5.2). One plugin serves the `agy` CLI, the Antigravity App and the Antigravity IDE.",
      NODE,
      ACCOUNT,
    ],
    repository: "Devleaps/tempa",
    install: ["agy plugin install https://github.com/Devleaps/tempa/tree/plugin-release-antigravity"],
    installNotes: [
      "Do not use `agy plugin import gemini` for Tempa: it copies the Gemini extension without its hooks, so Tempa's guardrails would be missing.",
      "When the private repository does not install from the URL, clone the release branch and install the folder: `git clone --branch plugin-release-antigravity --depth 1 https://github.com/Devleaps/tempa.git tempa`, then `agy plugin install ./tempa`.",
    ],
    login: "node ~/.gemini/config/plugins/tempa/bin/tempa-launch.mjs login",
    loginWhere: "in a terminal",
    check: [
      "`agy plugin list` shows the plugin; `/hooks` in the CLI shows Tempa's hook group `tempa`.",
      "Start a session in a repo: the profile is rendered into the repo's `.agents/` folder, kept out of git.",
    ],
    docs: `${INSTALL_DOCS}#antigravity`,
  },
];

/** The guides in the page's order, each named and marked as the capability matrix has it. */
export function harnessGuides(): HarnessGuide[] {
  return GUIDES.map((guide) => {
    const harness = HARNESSES.find((h) => h.id === guide.id)!;
    return { ...guide, name: harness.name, supported: harness.supported };
  });
}

/**
 * The prerequisites, with the git credential when the harness's plugin repository is private. The page does not
 * mention that it is private: access meanwhile is arranged outside the product.
 */
export function prerequisites(
  guide: HarnessGuide,
  privateRepos: readonly string[] = PRIVATE_PLUGIN_REPOS,
): string[] {
  return privateRepos.includes(guide.repository)
    ? [...guide.prerequisites, GIT_CREDENTIAL]
    : guide.prerequisites;
}

/**
 * The tenant to name in the login: the one the viewer works in, when it is not the tenant their sign-in belongs
 * to (they switched, TEMPA-066, or the sign-in has no tenant of its own, TEMPA-113). Without `--tenant` the
 * CLI logs the device in to the sign-in's own tenant. An older tempa-api does not say (`signin_tenant` absent).
 */
export function loginTenant(me: { tenant: string; signin_tenant?: string | null }): string | null {
  if (me.signin_tenant === undefined) return null;
  return me.signin_tenant === me.tenant ? null : me.tenant;
}

/** The login command for the harness, naming the tenant when it must. */
export function loginCommand(command: string, tenant: string | null): string {
  return tenant ? `${command} --tenant ${tenant}` : command;
}

/** The terminal login with the `tempa` CLI on the PATH, the same for every harness. */
export function terminalLogin(tenant: string | null): string {
  return loginCommand("tempa login", tenant);
}

/** The commands that check the device: the same CLI for every harness. */
export const CHECK_COMMANDS = ["tempa status", "tempa doctor"] as const;

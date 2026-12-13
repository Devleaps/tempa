/**
 * My devices (TEMPA-277): the viewer's own devices in words, and their setup status with the one next step the
 * overview shows. Pure, so it is tested without React.
 */
import type { CliStatus, DeviceConfigState, McpSignIn, MyDevice, MyDeviceList } from "./api-types";
import { INSTALL_DOCS } from "./get-started";
import { missingSignIns, serverName } from "./mcp-servers";
import { GET_STARTED_HREF, MY_DEVICES_HREF, MY_SERVERS_HREF } from "./nav";

export const CONFIG_LABEL: Record<DeviceConfigState, string> = {
  in_sync: "In sync",
  behind: "Behind",
  unknown: "Not reported yet",
};

export const CLI_LABEL: Record<CliStatus, string> = {
  current: "Up to date",
  outdated: "Update available",
  unsupported: "Update required",
  unknown: "Not reported yet",
};

/** How to update the Tempa plugin, which carries the CLI, per harness (docs/install.md, Updates). */
const UPDATE_COMMANDS: Record<string, string> = {
  "claude-code": "claude plugin marketplace update devleaps && claude plugin update tempa@devleaps",
  copilot: "copilot plugin marketplace update devleaps && copilot plugin update tempa@devleaps",
  codex: "codex plugin marketplace upgrade devleaps && codex plugin add tempa@devleaps",
  "gemini-cli": "gemini extensions update tempa",
};

/** The command that updates Tempa in the device's harness; null when the harness is unknown or has none. */
export function updateCommand(harness: string | null): string | null {
  return harness ? (UPDATE_COMMANDS[harness] ?? null) : null;
}

export function deviceName(device: MyDevice): string {
  return device.name ?? "an unnamed device";
}

export type CheckState = "ok" | "warn" | "todo" | "unknown";

export interface SetupCheck {
  label: string;
  state: CheckState;
  detail: string;
}

export interface NextStep {
  title: string;
  /** Text with `code` in backticks. */
  body: string;
  command?: string;
  href: string;
  link: string;
}

export interface SetupStatus {
  /** Enrolled, config in sync, CLI up to date: in that order. */
  checks: [SetupCheck, SetupCheck, SetupCheck];
  next: NextStep;
}

function count(n: number, one: string): string {
  return `${n} ${one}${n === 1 ? "" : "s"}`;
}

function enrolled(devices: MyDevice[]): SetupCheck {
  if (!devices.length) return { label: "Enrolled", state: "todo", detail: "No device logged in yet" };
  return { label: "Enrolled", state: "ok", detail: `${count(devices.length, "device")} logged in` };
}

function inSync(devices: MyDevice[]): SetupCheck {
  const label = "Config in sync";
  if (!devices.length) return { label, state: "todo", detail: "Once a device is logged in" };
  const behind = devices.filter((d) => d.config === "behind");
  if (behind.length) return { label, state: "warn", detail: `${count(behind.length, "device")} behind` };
  if (devices.every((d) => d.config === "unknown")) {
    return { label, state: "unknown", detail: "No session has reported its config yet" };
  }
  return { label, state: "ok", detail: "Every device that reported runs the current config" };
}

function cli(devices: MyDevice[], latest: string): SetupCheck {
  const label = "CLI up to date";
  if (!devices.length) return { label, state: "todo", detail: "Once a device is logged in" };
  const unsupported = devices.filter((d) => d.cli_status === "unsupported").length;
  if (unsupported) return { label, state: "warn", detail: `${count(unsupported, "device")} must update` };
  const outdated = devices.filter((d) => d.cli_status === "outdated").length;
  if (outdated)
    return { label, state: "warn", detail: `Version ${latest} is out for ${count(outdated, "device")}` };
  if (devices.every((d) => d.cli_status === "unknown")) {
    return { label, state: "unknown", detail: "No device has reported its version yet" };
  }
  return { label, state: "ok", detail: `Version ${latest}` };
}

function updateStep(device: MyDevice, required: boolean): NextStep {
  const command = updateCommand(device.harness) ?? undefined;
  return {
    title: required ? "Update Tempa: your organisation requires a newer version" : "Update Tempa",
    body: `Update the Tempa plugin on ${deviceName(device)}${command ? ":" : " in its harness."}`,
    command,
    href: INSTALL_DOCS,
    link: "How to update",
  };
}

/** Signing in to the per-user MCP servers of the profile that still need it (TEMPA-283). */
function connectStep(missing: McpSignIn[]): NextStep {
  const names = missing.map(serverName).join(" and ");
  return {
    title: "Connect your company context",
    body: `Sign in to ${names} once, so your coding agent sees what you may see there.`,
    href: MY_SERVERS_HREF,
    link: "Connect",
  };
}

/**
 * The one thing to do next, the most pressing first: install, a required update, company context to connect,
 * sync, a session, an update.
 */
function nextStep(devices: MyDevice[], signIns: McpSignIn[]): NextStep {
  if (!devices.length) {
    return {
      title: "Install Tempa and log in",
      body: "Install the Tempa plugin for the harness you use and log in once; your device shows up here.",
      href: GET_STARTED_HREF,
      link: "Install Tempa in your harness",
    };
  }
  const unsupported = devices.find((d) => d.cli_status === "unsupported");
  if (unsupported) return updateStep(unsupported, true);
  const missing = missingSignIns(signIns);
  if (missing.length) return connectStep(missing);
  const behind = devices.find((d) => d.config === "behind");
  if (behind) {
    return {
      title: "Get the current config",
      body: `${deviceName(behind)} runs an older config. Start a new session there, or run \`tempa sync\` in a repo.`,
      command: "tempa sync",
      href: MY_DEVICES_HREF,
      link: "See your devices",
    };
  }
  if (devices.every((d) => d.last_seen_at === null || d.config === "unknown")) {
    return {
      title: "Start a session",
      body: "Start a session of your coding agent in a repo: Tempa syncs your profile and the device reports in.",
      href: MY_DEVICES_HREF,
      link: "See your devices",
    };
  }
  const outdated = devices.find((d) => d.cli_status === "outdated");
  if (outdated) return updateStep(outdated, false);
  return {
    title: "You are set up",
    body: "Your devices run the current config and the latest Tempa. Nothing to do.",
    href: MY_DEVICES_HREF,
    link: "See your devices",
  };
}

/** The viewer's setup at a glance: three checks and the next step. */
export function setupStatus(list: MyDeviceList, signIns: McpSignIn[] = []): SetupStatus {
  const { devices } = list;
  return {
    checks: [enrolled(devices), inSync(devices), cli(devices, list.latest_cli_version)],
    next: nextStep(devices, signIns),
  };
}

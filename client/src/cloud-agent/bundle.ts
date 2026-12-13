// The Copilot cloud agent's offline policy bundle (TEMPA-163). The cloud agent reads only hooks committed in the
// repo and cannot reach Tempa (its firewall blocks hosts that are not allowlisted), so an opted-in repo carries
// what the hook needs in `.github/tempa/`: the CLI, the compiled policy module and this bundle, a stripped-down
// profile with the policies and nothing personal. A repo owner accepts it through a pull request; Tempa never
// commits it silently. The control plane builds and signs the bundle (TEMPA-226, GET /v1/cloud-agent/bundle);
// the hooks file pins the signing key, so a bundle the agent (or anyone) edited fails and the hook denies.
// Pure: building and checking the files, no I/O.
import type { SigningKey } from "../discovery.js";
import type { OfflineRules, PolicyWasm } from "../generated/index.js";
import { SignatureError, verifySigned } from "../signature.js";

export const BUNDLE_DIR = ".github/tempa";
export const HOOKS_FILE = ".github/hooks/tempa.json";
export const CLI_FILE = `${BUNDLE_DIR}/tempa.mjs`;
export const MODULE_FILE = `${BUNDLE_DIR}/policy.wasm`;
export const BUNDLE_FILE = `${BUNDLE_DIR}/bundle.json`;
export const README_FILE = `${BUNDLE_DIR}/README.md`;
export const PRE_TOOL_USE_TIMEOUT_SEC = 10;

export const BUNDLE_KIND = "tempa-cloud-agent-bundle";

export interface CloudAgentBundle {
  /** Keeps a bundle from passing as a profile (both are signed with the profile key). */
  kind: typeof BUNDLE_KIND;
  format: 1;
  generated_at: string;
  cli_version: string;
  tenant: { id: string; name: string };
  /** The tenant node the profile was resolved for (its dotted path). */
  node: string;
  repo: string | null;
  /** The config version the policies come from. */
  profile_version: string;
  policies: {
    bundles: string[];
    default_decision: "allow" | "deny" | "ask";
    allow_external_mcp: boolean;
    wasm: PolicyWasm;
  };
  /** What a shell call gets when the module cannot decide it. */
  offline: OfflineRules;
  /** The control plane's Ed25519 signature over the rest, with the profile signing key. */
  signature: { alg: string; key_id: string; value: string };
}

export class BundleError extends Error {}

/** A signing key's id and public key as the hooks file pins them: `<key id>:<base64url public key>`. */
const KEY_ID = /^[A-Za-z0-9._-]{1,64}$/;
const PUBLIC_KEY = /^[A-Za-z0-9_-]{43}$/;

export function bundleKeyArg(key: Pick<SigningKey, "key_id" | "public_key">): string {
  if (!KEY_ID.test(key.key_id) || !PUBLIC_KEY.test(key.public_key))
    throw new BundleError(`The control plane's signing key ${key.key_id} cannot be pinned`);
  return `${key.key_id}:${key.public_key}`;
}

export function parseBundleKey(value: string): SigningKey {
  const [key_id = "", public_key = ""] = value.split(":");
  if (!KEY_ID.test(key_id) || !PUBLIC_KEY.test(public_key))
    throw new BundleError("--bundle-key is not <key id>:<base64url Ed25519 public key>");
  return { key_id, alg: "Ed25519", public_key };
}

/**
 * Throws BundleError unless the bundle is signed with exactly the pinned key: another key id (even one the
 * control plane publishes) is refused, and so is any edit after signing.
 */
export function verifyBundle(bundle: CloudAgentBundle, pinned: SigningKey): void {
  if (bundle.signature?.key_id !== pinned.key_id)
    throw new BundleError(
      `${BUNDLE_FILE} is signed with key ${bundle.signature?.key_id ?? "(none)"}, not the pinned key ${pinned.key_id}`,
    );
  try {
    verifySigned(bundle, [pinned], "cloud agent bundle");
  } catch (err) {
    if (err instanceof SignatureError) throw new BundleError(`${BUNDLE_FILE}: ${err.message}`);
    throw err;
  }
}

const SHA256 = /^[0-9a-f]{64}$/;
const DECISIONS = new Set(["allow", "deny", "ask"]);

/** A bundle read from the repo, checked field by field; throws BundleError on anything else. */
export function parseBundle(text: string): CloudAgentBundle {
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    throw new BundleError(`${BUNDLE_FILE} is not JSON`);
  }
  const b = raw as Partial<CloudAgentBundle>;
  const p = b?.policies;
  const valid =
    !!b &&
    b.kind === BUNDLE_KIND &&
    b.format === 1 &&
    !!b.signature &&
    typeof b.signature.key_id === "string" &&
    typeof b.signature.value === "string" &&
    typeof b.profile_version === "string" &&
    !!p &&
    Array.isArray(p.bundles) &&
    p.bundles.every((n) => typeof n === "string") &&
    DECISIONS.has(p.default_decision as string) &&
    typeof p.allow_external_mcp === "boolean" &&
    !!p.wasm &&
    SHA256.test(p.wasm.sha256) &&
    typeof p.wasm.abi === "string" &&
    !!b.offline &&
    Array.isArray(b.offline.allow_tools) &&
    DECISIONS.has(b.offline.default_decision);
  if (!valid) throw new BundleError(`${BUNDLE_FILE} is not a signed Tempa cloud agent bundle (format 1)`);
  return b as CloudAgentBundle;
}

/**
 * `.github/hooks/tempa.json`: Copilot's hooks file (version 1) with one preToolUse hook that runs the committed
 * CLI against the committed bundle, verified with the pinned signing key. Paths come from the repo's top level,
 * wherever Copilot runs the hook from.
 */
export function hooksFile(key: Pick<SigningKey, "key_id" | "public_key">): string {
  const top = '"$(git rev-parse --show-toplevel)"';
  const bash =
    `node ${top}/${CLI_FILE} hook --harness copilot --event preToolUse --bundle ${top}/${BUNDLE_DIR}` +
    ` --bundle-key ${bundleKeyArg(key)}`;
  const hooks = {
    version: 1,
    hooks: { preToolUse: [{ type: "command", bash, timeoutSec: PRE_TOOL_USE_TIMEOUT_SEC }] },
  };
  return `${JSON.stringify(hooks, null, 2)}\n`;
}

export function readme(bundle: CloudAgentBundle): string {
  return `# Tempa guardrails for the Copilot cloud agent

These files make the GitHub Copilot cloud agent check every shell command it runs in this repo against
${bundle.tenant.name}'s Tempa policies (${bundle.policies.bundles.join(", ")}; config version
${bundle.profile_version}), the same way they are checked on developers' laptops. They were added by
\`tempa copilot cloud-agent enable\` and accepted through a pull request.

| File | What |
|------|------|
| \`.github/hooks/tempa.json\` | The cloud agent's preToolUse hook: runs the CLI below for each tool call, with Tempa's signing key (\`--bundle-key\`) pinned |
| \`tempa.mjs\` | The Tempa CLI ${bundle.cli_version}, one file, no dependencies (Node 20 or newer) |
| \`policy.wasm\` | The policies compiled by Tempa; its sha256 is in \`bundle.json\` and checked before use |
| \`bundle.json\` | The policies' settings: bundles, default decision, offline rules. Nothing personal. Signed by Tempa: an edited bundle fails the check and the hook then blocks every tool call |

The cloud agent may not change these files: the hook denies its edits to this folder and to the hooks file, and
shell commands that name them. It reads the bundle once per session, so a bundle switched mid-session is not used.

The hook needs no network: the cloud agent's firewall does not have to allow any Tempa host. Shell commands
are decided from \`policy.wasm\`; other tools are left to Copilot. A command the policies deny is blocked, and one
they would ask about is blocked too (the cloud agent turns ask into deny).

To update the policies, run \`tempa copilot cloud-agent enable\` again: it opens a new pull request. To stop,
delete \`.github/hooks/tempa.json\` and this folder.
`;
}

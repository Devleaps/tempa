import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api";
import type { ConfigSourceState, ConfigSyncList } from "@/lib/api-types";
import { STORE_OFF, toForm, type SourceForm, type StoredCredentials } from "@/lib/git-source";
import { ConfigSourceView, DisconnectText, NoSourceText, ResetHostsText } from "./config-source-view";
import { SourceFields, TestOutcome, type SourceFieldsProps } from "./git-source-dialog";

const noop = () => undefined;
const ON: StoredCredentials = { storeEnabled: true, sshKey: null, tokenStored: false };
const OFF: StoredCredentials = { storeEnabled: false, sshKey: null, tokenStored: false };
const KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample tempa-acme";

function fields(form: Partial<SourceForm>, over: Partial<SourceFieldsProps> = {}): string {
  return renderToStaticMarkup(
    <SourceFields
      form={{ ...toForm(null), ...form }}
      onChange={noop}
      github={{ available: false, credentials: null }}
      stored={ON}
      generated={null}
      generating={false}
      onGenerate={noop}
      token=""
      onToken={noop}
      mode="managed"
      error={null}
      onSubmit={noop}
      {...over}
    />,
  );
}

describe("the Connect dialog's form (TEMPA-210)", () => {
  it("asks for URL, branch, folder, interval and credentials, and says a managed tenant stays managed", () => {
    const html = fields({});
    for (const label of [
      "Repository URL (https or SSH)",
      "Branch",
      "Folder with tenant.yaml",
      "Catch-up every",
    ]) {
      expect(html).toContain(label);
    }
    expect(html).toContain('value="main"');
    expect(html).toContain('value="300"');
    expect(html).toContain("Tempa stays the source of truth");
    expect(html).toContain("Preview the import");
    expect(html).toContain("None: a public https repository");
    expect(html).not.toContain("GitHub: read with");
    expect(fields({}, { mode: "git" })).toContain("the next sync publishes the branch head");
  });

  it("public https (none): no credentials step", () => {
    const html = fields({ url: "https://gitlab.example.com/acme/config.git", auth: "none" });
    expect(html).toContain("it must be public");
    expect(html).not.toContain("Deploy key</h3>");
    expect(html).not.toContain("git-source-token");
    // A deploy key needs the SSH URL: that choice is disabled for https.
    expect(html).toMatch(/<input type="radio" disabled="" name="git-source-auth"\/>Deploy key/);
  });

  it("deploy key: Generate a deploy key first, then the public key with copy and per-host steps", () => {
    const before = fields({ url: "git@gitlab.example.com:acme/config.git", auth: "ssh_key" });
    expect(before).toContain("Generate a deploy key");
    expect(before).not.toContain("ssh-ed25519");
    const after = fields(
      { url: "git@gitlab.example.com:acme/config.git", auth: "ssh_key" },
      { generated: { publicKey: KEY, fingerprint: "SHA256:abc" } },
    );
    expect(after).toContain(KEY);
    expect(after).toContain("Copy: the deploy key");
    expect(after).toContain("SHA256:abc");
    expect(after).toContain("<strong>read-only</strong> deploy key");
    for (const host of ["GitHub:", "GitLab:", "Bitbucket:", "Azure DevOps:"]) expect(after).toContain(host);
    expect(after).toContain("leave Allow write access off");
    expect(after).toContain("Generate a new key");
    // An SSH URL takes only a deploy key.
    expect(after).toMatch(/<input type="radio" disabled="" name="git-source-auth"\/>None/);
    const stored = fields(
      { url: "git@gitlab.example.com:acme/config.git", auth: "ssh_key" },
      {
        stored: {
          ...ON,
          sshKey: {
            name: "git_ssh_key",
            kind: "git_ssh_key",
            has_value: true,
            created_by: null,
            created_at: null,
            rotated_at: null,
            last_used_at: null,
            public_key: KEY,
          },
        },
      },
    );
    expect(stored).toContain(KEY);
  });

  it("token: a write-only password field, the user name and per-host steps; never the token", () => {
    const html = fields(
      { url: "https://dev.azure.example.com/org/project/_git/config", auth: "https_token" },
      { token: "example-token" },
    );
    expect(html).toContain('type="password"');
    expect(html).toContain("write-only: stored encrypted, never shown again");
    expect(html).toContain("User name (optional");
    expect(html).toContain("Code: Read");
    expect(html).toContain("x-token-auth");
    const stored = fields(
      { url: "https://gitlab.example.com/acme/config.git", auth: "https_token" },
      { stored: { ...ON, tokenStored: true } },
    );
    expect(stored).toContain("A token is stored; enter a new one to replace it");
  });

  it("store off: says so plainly, still allows a public repository", () => {
    const html = fields({ url: "https://gitlab.example.com/acme/config.git", auth: "none" }, { stored: OFF });
    expect(html).toContain(STORE_OFF.replaceAll("'", "&#x27;"));
    expect(html).toMatch(/<input type="radio" name="git-source-auth" checked=""\/>None/);
    expect(html).toMatch(/<input type="radio" disabled="" name="git-source-auth"\/>Token/);
    expect(html).not.toContain("Generate a deploy key");
  });

  it("shows the API's validation errors and the form's own", () => {
    const refused = new ApiError("updateTenantSettings", 422, "Value error, a Git URL Tempa must not reach");
    expect(fields({}, { error: refused })).toContain("Value error, a Git URL Tempa must not reach");
    const conflict = new ApiError(
      "updateTenantSettings",
      409,
      "acme/config is already the config source of another tenant",
    );
    expect(fields({}, { error: conflict })).toMatch(/role="alert"[^>]*>acme\/config is already/);
    expect(fields({}, { error: new ApiError("setSecret", 503, "off") })).toContain("ask your Tempa operator");
    expect(fields({}, { error: "Enter the repository's URL." })).toContain(
      "Enter the repository&#x27;s URL.",
    );
  });

  it("offers a GitHub source when the tenant's GitHub App is bound", () => {
    const html = fields({}, { github: { available: true, credentials: "github_app" } });
    expect(html).toContain("GitHub: read with Tempa&#x27;s GitHub App");
    const repo = fields({ kind: "github" }, { github: { available: true, credentials: "github_app" } });
    expect(repo).toContain("Repository (owner/name)");
    expect(repo).not.toContain("Credentials</legend>");
  });
});

const SYNCS: ConfigSyncList = { syncs: [] };
const EMPTY: ConfigSourceState = {
  tenant: "coa",
  source: null,
  from: "default",
  syncable: false,
  credentials: null,
  webhook: null,
  git_known_hosts: [],
  newest_version: null,
};
const CONNECTED: ConfigSourceState = {
  ...EMPTY,
  from: "tenant",
  source: {
    kind: "git",
    url: "git@gitlab.example.com:acme/config.git",
    branch: "main",
    path: "",
    auth: { type: "ssh_key", secret: "git_ssh_key", username: null },
    sync_interval_seconds: 300,
  },
  syncable: true,
  credentials: { secret: "git_ssh_key", present: true, type: "ssh_key", public_key: KEY },
  webhook: {
    url: "https://tempa.example.com/v1/config/source/webhook/coa",
    secret: "webhook_secret",
    secret_present: false,
    branches: ["main"],
    setup: { gitlab: "Settings → Webhooks → Add new webhook" },
  },
};

function card(state: ConfigSourceState, mode: "git" | "managed"): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <ConfigSourceView initial={state} syncs={SYNCS} mode={mode} home={false} githubApp={null} />
    </QueryClientProvider>,
  );
}

describe("the Config source card (TEMPA-210)", () => {
  it("without a repository: Connect a repository, and the hint points to it", () => {
    const html = card(EMPTY, "managed");
    expect(html).toContain(">Connect a repository</button>");
    expect(html).toContain("use Connect a repository above");
    expect(html).not.toContain("tenant settings");
    expect(html).toContain("Source of truth");
    expect(renderToStaticMarkup(<NoSourceText canConnect={false} />)).toContain("A platform owner");
  });

  it("without a repository: points to the public config template to start one", () => {
    const html = card(EMPTY, "managed");
    expect(html).toContain('href="https://github.com/Devleaps/tempa-config-template"');
    expect(html).toContain("tenant.yaml");
    expect(card(CONNECTED, "git")).not.toContain("tempa-config-template");
  });

  it("with a repository: what it is, Change, Disconnect, the deploy key, Sync now and the webhook", () => {
    const html = card(CONNECTED, "git");
    expect(html).toContain("git@gitlab.example.com:acme/config.git@main, ssh_key git_ssh_key");
    expect(html).toContain(">Change</button>");
    expect(html).toContain(">Disconnect</button>");
    expect(html).toContain(KEY);
    expect(html).toMatch(/<button type="button" class="[^"]*">Sync now<\/button>/);
    expect(html).toContain("https://tempa.example.com/v1/config/source/webhook/coa");
    expect(html).toContain("Copy: the webhook URL");
    expect(html).toContain("Generate the secret");
    expect(html).toContain("GitLab:");
  });

  it("in managed mode Sync now is off and says how to switch the source of truth to Git", () => {
    const html = card(CONNECTED, "managed");
    expect(html).toMatch(/disabled="">Sync now/);
    expect(html).toContain("the Git sync is off. To sync from the repository, switch the");
    expect(html).toContain("push the live config to a new branch first");
  });

  it("a source from the installation's environment can be replaced, not disconnected", () => {
    const html = card({ ...CONNECTED, from: "environment" }, "git");
    expect(html).toContain("Set by the installation&#x27;s environment");
    expect(html).not.toContain(">Disconnect</button>");
  });

  it("confirms what disconnecting does", () => {
    expect(renderToStaticMarkup(<DisconnectText mode="git" />)).toContain(
      "Tempa becomes the source of truth",
    );
    expect(renderToStaticMarkup(<DisconnectText mode="managed" />)).toContain(
      "Tempa is the source of truth already",
    );
    expect(renderToStaticMarkup(<DisconnectText mode="git" />)).toContain(
      "Remove the deploy key and the webhook",
    );
  });
});

describe("Test the connection and the pinned host keys (TEMPA-272)", () => {
  const ok = {
    ok: true,
    branch: "main",
    sha: "0123456789abcdef0123",
    host_keys: [],
    error: null,
    reason: null,
  };

  it("shows a passed test in the form, with the head and a first-seen host key to compare", () => {
    const html = fields({}, { tested: { ...ok, host_keys: ["gitlab.example.com ssh-ed25519 AAAAexample"] } });
    expect(html).toContain('role="status"');
    expect(html).toContain("Connected: main is at 0123456789ab. Nothing is saved yet.");
    expect(html).toContain("compare it with your Git host");
    expect(html).toContain("gitlab.example.com ssh-ed25519 AAAAexample");
  });

  it("shows a failed test as an alert with git's reason and what to fix", () => {
    const failed = {
      ...ok,
      ok: false,
      sha: null,
      error: "branch 'prod' does not exist on gitlab.example.com",
    };
    const html = renderToStaticMarkup(<TestOutcome result={{ ...failed, reason: "branch" }} />);
    expect(html).toContain('role="alert"');
    expect(html).toContain("The test failed: branch &#x27;prod&#x27; does not exist on gitlab.example.com.");
    expect(html).toContain("Check the branch name");
    expect(fields({}, { tested: null })).not.toContain("The test failed");
  });

  it("lists the pinned SSH host keys with Reset, and confirms what Reset does", () => {
    const html = card(
      { ...CONNECTED, git_known_hosts: ["gitlab.example.com ssh-ed25519 AAAAexample"] },
      "git",
    );
    expect(html).toContain("Pinned SSH host keys");
    expect(html).toContain("gitlab.example.com ssh-ed25519 AAAAexample");
    expect(html).toContain("Reset the pinned host keys");
    expect(card(CONNECTED, "git")).not.toContain("Pinned SSH host keys");
    expect(renderToStaticMarkup(<ResetHostsText />)).toContain("the next sync pins the key the server");
  });
});

import { describe, expect, it, vi } from "vitest";
import { ApiError, createApiClient } from "./api";
import type { GitHubAppState, GitSourceSettings, TenantSecretList } from "./api-types";
import {
  STORE_OFF,
  TEST_FIX,
  authForUrl,
  connectBody,
  credentialsMissing,
  disconnectBody,
  fromForm,
  githubChoice,
  sourceError,
  storedCredentials,
  testBody,
  testText,
  toForm,
  urlScheme,
  type SourceForm,
} from "./git-source";

const NO_GITHUB = { available: false, credentials: null };

function form(over: Partial<SourceForm> = {}): SourceForm {
  return { ...toForm(null), ...over };
}

const SSH_SOURCE: GitSourceSettings = {
  kind: "git",
  url: "git@gitlab.example.com:acme/tempa-config.git",
  branch: "main",
  path: "",
  auth: { type: "ssh_key", secret: "git_ssh_key", username: null },
  sync_interval_seconds: 300,
};

function secrets(enabled: boolean, names: string[] = []): TenantSecretList {
  return {
    store: { enabled, provider: enabled ? "local" : null, kek_id: enabled ? "k1" : null },
    secrets: names.map((name) => ({
      name,
      kind: name.split(":")[0]!,
      has_value: true,
      created_by: "owner@example.com",
      created_at: null,
      rotated_at: null,
      last_used_at: null,
      ...(name.startsWith("git_ssh_key")
        ? { public_key: "ssh-ed25519 AAAA tempa", fingerprint: "SHA256:x" }
        : {}),
    })),
    environment_fallback: [],
  };
}

describe("the repository URL (TEMPA-210)", () => {
  it("tells https from SSH, and refuses what tempa-api refuses", () => {
    expect(urlScheme("https://gitlab.example.com/acme/config.git")).toBe("https");
    expect(urlScheme("ssh://git@git.example.com:2222/team/repo.git")).toBe("ssh");
    expect(urlScheme("git@gitlab.example.com:acme/config.git")).toBe("ssh");
    expect(urlScheme("http://gitlab.example.com/acme/config.git")).toBe("other");
    expect(urlScheme("file:///srv/repo")).toBe("other");
    expect(urlScheme("ext::sh -c touch")).toBe("other");
    expect(urlScheme("  ")).toBe("empty");
  });

  it("picks the auth a URL needs: a deploy key for SSH, none or a token for https", () => {
    expect(authForUrl("git@gitlab.example.com:acme/config.git", "none")).toBe("ssh_key");
    expect(authForUrl("https://gitlab.example.com/acme/config.git", "ssh_key")).toBe("none");
    expect(authForUrl("https://gitlab.example.com/acme/config.git", "https_token")).toBe("https_token");
  });
});

describe("the config source from the form (TEMPA-210)", () => {
  it("builds a public https source with no credentials", () => {
    const result = fromForm(
      form({ url: " https://gitlab.example.com/acme/config.git ", path: "/tempa/", interval: "600" }),
      NO_GITHUB,
    );
    expect(result).toEqual({
      source: {
        kind: "git",
        url: "https://gitlab.example.com/acme/config.git",
        branch: "main",
        path: "tempa",
        auth: { type: "none", secret: null, username: null },
        sync_interval_seconds: 600,
      },
    });
  });

  it("builds a deploy-key source on an SSH URL, keeping a labelled key", () => {
    expect(fromForm(form({ url: SSH_SOURCE.url, auth: "ssh_key" }), NO_GITHUB)).toEqual({
      source: SSH_SOURCE,
    });
    const labelled = toForm({ ...SSH_SOURCE, auth: { ...SSH_SOURCE.auth, secret: "git_ssh_key:acme" } });
    const result = fromForm(labelled, NO_GITHUB);
    expect("source" in result && result.source.kind === "git" && result.source.auth.secret).toBe(
      "git_ssh_key:acme",
    );
  });

  it("builds a token source on an https URL with its user name", () => {
    const result = fromForm(
      form({
        url: "https://bitbucket.example.com/acme/config.git",
        auth: "https_token",
        username: "x-token-auth",
      }),
      NO_GITHUB,
    );
    expect("source" in result && result.source).toMatchObject({
      auth: { type: "https_token", secret: "git_token", username: "x-token-auth" },
    });
  });

  it("refuses a missing URL, credentials in it, a mismatched auth and a bad interval", () => {
    expect(fromForm(form(), NO_GITHUB)).toEqual({ error: "Enter the repository's URL." });
    expect(fromForm(form({ url: "https://user:secret@gitlab.example.com/a/b.git" }), NO_GITHUB)).toEqual({
      error: expect.stringContaining("Leave credentials out of the URL") as unknown as string,
    });
    expect(fromForm(form({ url: SSH_SOURCE.url, auth: "none" }), NO_GITHUB)).toEqual({
      error: "An SSH URL needs a deploy key.",
    });
    expect(
      fromForm(form({ url: "https://gitlab.example.com/a/b.git", auth: "ssh_key" }), NO_GITHUB),
    ).toMatchObject({ error: expect.stringContaining("SSH URL") as unknown as string });
    expect(fromForm(form({ url: "http://gitlab.example.com/a/b.git" }), NO_GITHUB)).toMatchObject({
      error: expect.stringContaining("https://") as unknown as string,
    });
    for (const interval of ["-1", "86401", "5m", ""]) {
      expect(
        fromForm(form({ url: "https://gitlab.example.com/a/b.git", interval }), NO_GITHUB),
      ).toMatchObject({
        error: expect.stringContaining("0 to 86400") as unknown as string,
      });
    }
  });

  it("offers a github source only with credentials tempa-api may use for this tenant", () => {
    const app: GitHubAppState = {
      enabled: true,
      app: "tempa",
      binding: { installation_id: 7, account: "acme" },
      credentials: "github_app",
    };
    expect(githubChoice(false, app, null)).toEqual({ available: true, credentials: "github_app" });
    expect(githubChoice(false, { ...app, binding: null }, null)).toEqual(NO_GITHUB);
    expect(githubChoice(false, null, SSH_SOURCE)).toEqual(NO_GITHUB);
    expect(githubChoice(true, null, null)).toEqual({ available: true, credentials: null });
    const result = fromForm(
      form({ kind: "github", repo: "acme/tempa-config" }),
      githubChoice(false, app, null),
    );
    expect(result).toEqual({
      source: {
        kind: "github",
        repo: "acme/tempa-config",
        branch: "main",
        overlay_repo: null,
        overlay_branch: "main",
        sync_interval_seconds: 300,
        credentials: "github_app",
        check_fork_pull_requests: false,
      },
    });
    // A stored opt-in for pull requests from forks (TEMPA-221) survives a save from the form.
    const optedIn = toForm({
      kind: "github",
      repo: "acme/tempa-config",
      branch: "main",
      overlay_repo: null,
      overlay_branch: "main",
      sync_interval_seconds: 300,
      check_fork_pull_requests: true,
    });
    expect(fromForm(optedIn, githubChoice(false, app, null))).toMatchObject({
      source: { check_fork_pull_requests: true },
    });
    expect(fromForm(form({ kind: "github", repo: "acme" }), githubChoice(true, null, null))).toEqual({
      error: "Enter the GitHub repository as owner/name.",
    });
    expect(fromForm(form({ kind: "github", repo: "acme/x" }), NO_GITHUB)).toMatchObject({
      error: expect.any(String),
    });
  });
});

describe("the credentials a source needs (TEMPA-210)", () => {
  it("reads the deploy key and token from the secret list, never a value", () => {
    expect(storedCredentials(secrets(true, ["git_ssh_key", "git_token"]), { secret: null })).toMatchObject({
      storeEnabled: true,
      sshKey: { public_key: "ssh-ed25519 AAAA tempa" },
      tokenStored: true,
    });
    expect(
      storedCredentials(secrets(true, ["git_ssh_key"]), { secret: "git_ssh_key:acme" }).sshKey,
    ).toBeNull();
    expect(storedCredentials(secrets(false), { secret: null }).storeEnabled).toBe(false);
  });

  it("asks for the deploy key or the token first, and says when the store is off", () => {
    const on = { storeEnabled: true, key: false, token: false };
    expect(credentialsMissing("none", { ...on, storeEnabled: false })).toBeNull();
    expect(credentialsMissing("ssh_key", { ...on, storeEnabled: false })).toBe(STORE_OFF);
    expect(credentialsMissing("https_token", { ...on, storeEnabled: false })).toBe(STORE_OFF);
    expect(credentialsMissing("ssh_key", on)).toContain("Generate the deploy key");
    expect(credentialsMissing("ssh_key", { ...on, key: true })).toBeNull();
    expect(credentialsMissing("https_token", on)).toBe("Enter the access token.");
    expect(credentialsMissing("https_token", { ...on, token: true })).toBeNull();
    expect(STORE_OFF).toContain("ask your Tempa operator");
  });
});

describe("saving and disconnecting (TEMPA-210)", () => {
  it("keeps a managed tenant managed when a repository is connected", () => {
    expect(connectBody(SSH_SOURCE, "managed")).toEqual({ config_source: SSH_SOURCE, config_mode: "managed" });
    expect(connectBody(SSH_SOURCE, "git")).toEqual({ config_source: SSH_SOURCE });
  });

  it("clears the source, and makes a Git tenant managed", () => {
    expect(disconnectBody("managed")).toEqual({ config_source: null });
    expect(disconnectBody("git")).toEqual({ config_source: null, config_mode: "managed" });
  });

  it("sends the token write-only before the settings, and the PATCH body as built", async () => {
    const fetch = vi.fn<(url: string | URL | Request, init?: RequestInit) => Promise<Response>>(
      async () => new Response(JSON.stringify({ secret: { name: "git_token" } }), { status: 200 }),
    );
    const api = createApiClient({ baseUrl: "/api/tempa", fetch });
    await api.tenantSecrets();
    await api.setSecret("git_token", "example-token");
    await api.generateSecret("git_ssh_key");
    await api.updateTenantSettings(connectBody(SSH_SOURCE, "managed"));
    await api.updateTenantSettings(disconnectBody("git"));
    expect(fetch.mock.calls.map(([url, init]) => [init?.method, url, init?.body ?? null])).toEqual([
      ["GET", "/api/tempa/v1/tenant/secrets", null],
      ["PUT", "/api/tempa/v1/tenant/secrets/git_token", '{"value":"example-token"}'],
      ["POST", "/api/tempa/v1/tenant/secrets/git_ssh_key/generate", "{}"],
      [
        "PATCH",
        "/api/tempa/v1/tenant/settings",
        JSON.stringify({ config_source: SSH_SOURCE, config_mode: "managed" }),
      ],
      ["PATCH", "/api/tempa/v1/tenant/settings", '{"config_source":null,"config_mode":"managed"}'],
    ]);
  });

  it("words the API's refusals: its own message, the store's for a 503 on a secret", () => {
    expect(
      sourceError(
        new ApiError("updateTenantSettings", 422, "Value error, an ssh URL needs auth type ssh_key"),
      ),
    ).toBe("Value error, an ssh URL needs auth type ssh_key");
    expect(
      sourceError(
        new ApiError(
          "updateTenantSettings",
          409,
          "acme/config is already the config source of another tenant",
        ),
      ),
    ).toContain("another tenant");
    expect(sourceError(new ApiError("updateTenantSettings", 400, "bad request"))).toBe("bad request");
    expect(sourceError(new ApiError("setSecret", 503, "the secret store is not configured"))).toBe(STORE_OFF);
    expect(sourceError(new ApiError("generateSecret", 503, "the secret store is not configured"))).toBe(
      STORE_OFF,
    );
    expect(sourceError(new ApiError("updateTenantSettings", 403, "forbidden"))).toContain("platform owner");
    expect(sourceError(new ApiError("updateTenantSettings", 401, ""))).toContain("session ended");
  });
});

describe("Test the connection (TEMPA-272)", () => {
  const TOKEN_SOURCE: GitSourceSettings = {
    ...SSH_SOURCE,
    url: "https://gitlab.example.com/acme/tempa-config.git",
    auth: { type: "https_token", secret: "git_token", username: null },
  };

  it("sends a typed token only with an https_token source, and nothing for a key", () => {
    expect(testBody(TOKEN_SOURCE, "typed")).toEqual({ config_source: TOKEN_SOURCE, token: "typed" });
    expect(testBody(TOKEN_SOURCE, "")).toEqual({ config_source: TOKEN_SOURCE });
    expect(testBody(SSH_SOURCE, "typed")).toEqual({ config_source: SSH_SOURCE });
  });

  it("calls POST /v1/config/source/test through the BFF", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ok: true }), { status: 200 }));
    const api = createApiClient({ baseUrl: "/api/tempa", fetch: fetchMock });
    await api.testConfigSource(testBody(SSH_SOURCE, ""));
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/tempa/v1/config/source/test");
    expect(init.method).toBe("POST");
  });

  it.each([
    ["url", "Check the repository URL."],
    ["credentials", "generate the deploy key, or enter the token"],
    ["host_key", "not the one Tempa pinned"],
    ["branch", "Check the branch name"],
    ["access", "add the deploy key to this repository (read-only)"],
    ["unreachable", "reachable from the internet"],
  ] as const)("says what to fix after a %s failure", (reason, fix) => {
    const result = { ok: false, branch: "main", sha: null, host_keys: [], error: "git said no", reason };
    const text = testText(result);
    expect(text.ok).toBe(false);
    expect(text.lines[0]).toBe("The test failed: git said no.");
    expect(text.lines[1]).toContain(fix);
    expect(TEST_FIX[reason]).toBe(text.lines[1]);
  });
});

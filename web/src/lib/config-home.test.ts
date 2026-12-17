import { describe, expect, it } from "vitest";
import { ApiError } from "./api";
import {
  browseUrl,
  configFileUrl,
  configHome,
  configNodeUrl,
  noLiveConfig,
  versionCommitUrl,
} from "./config-home";
import type { ConfigRepo } from "./env";

const INSTALLATION: ConfigRepo = { url: "https://github.com/Devleaps/tempa-config-example", branch: "main" };

describe("where a tenant's config is edited", () => {
  it("is Tempa itself for a managed tenant: no repo links at all", () => {
    const home = configHome({ mode: "managed", source: null, source_from: "default" }, INSTALLATION);
    expect(home).toEqual({ managed: true, name: null, url: null, files: null });
    expect(configNodeUrl(home, { id: "coa", kind: "tenant" })).toBeNull();
    expect(configFileUrl(home, "standards/python.md")).toBeNull();
    expect(versionCommitUrl(home, { sha: "abc123", source: "ui" })).toBeNull();
  });

  it("stays Tempa for a managed tenant that keeps a Git source for switching back", () => {
    const listing = {
      mode: "managed" as const,
      source: { kind: "github" as const, repo: "Acme/config", branch: "main", path: "" },
      source_from: "tenant" as const,
    };
    expect(configHome(listing, INSTALLATION).managed).toBe(true);
  });

  it("is the tenant's own GitHub repo, never the installation's", () => {
    const home = configHome(
      {
        mode: "git",
        source: { kind: "github", repo: "Coa/tempa-config", branch: "prod", path: "" },
        source_from: "tenant",
      },
      INSTALLATION,
    );
    expect(home.name).toBe("Coa/tempa-config");
    expect(home.url).toBe("https://github.com/Coa/tempa-config");
    expect(configNodeUrl(home, { id: "team-web", source: "nodes/team-web/node.yaml" })).toBe(
      "https://github.com/Coa/tempa-config/blob/prod/nodes/team-web/node.yaml",
    );
    expect(configNodeUrl(home, { id: "coa", kind: "tenant" })).toBe(
      "https://github.com/Coa/tempa-config/blob/prod/tenant.yaml",
    );
    expect(versionCommitUrl(home, { sha: "abc123", source: "github" })).toBe(
      "https://github.com/Coa/tempa-config/commit/abc123",
    );
  });

  it("links a Git source on GitHub inside its folder", () => {
    const home = configHome(
      {
        mode: "git",
        source: { kind: "git", url: "git@github.com:Coa/platform.git", branch: "main", path: "tempa" },
        source_from: "tenant",
      },
      INSTALLATION,
    );
    expect(home.url).toBe("https://github.com/Coa/platform");
    expect(configFileUrl(home, "standards/python.md")).toBe(
      "https://github.com/Coa/platform/blob/main/tempa/standards/python.md",
    );
    expect(configNodeUrl(home, { id: "coa", kind: "tenant" })).toBe(
      "https://github.com/Coa/platform/blob/main/tempa/tenant.yaml",
    );
  });

  it("links the repo page of another Git host but no single files", () => {
    const home = configHome(
      {
        mode: "git",
        source: { kind: "git", url: "https://gitlab.example.com/acme/config.git", branch: "main", path: "" },
        source_from: "tenant",
      },
      INSTALLATION,
    );
    expect(home).toMatchObject({
      managed: false,
      url: "https://gitlab.example.com/acme/config",
      files: null,
    });
    expect(home.name).toBe("gitlab.example.com/acme/config");
    expect(configNodeUrl(home, { id: "team-web", source: "nodes/team-web/node.yaml" })).toBeNull();
  });

  it("names an SSH remote on an unknown host without a link", () => {
    const home = configHome(
      {
        mode: "git",
        source: {
          kind: "git",
          url: "ssh://git@git.example.com:2222/acme/config.git",
          branch: "main",
          path: "",
        },
        source_from: "tenant",
      },
      INSTALLATION,
    );
    expect(home.url).toBeNull();
    expect(home.name).toBe("git@git.example.com:2222/acme/config");
  });

  it("falls back to the installation's repo for the home tenant without a source of its own", () => {
    const home = configHome(
      {
        mode: "git",
        source: { kind: "github", repo: "Devleaps/tempa-config-example", branch: "main", path: "" },
        source_from: "environment",
      },
      { ...INSTALLATION, branch: "release" },
    );
    expect(home.url).toBe(INSTALLATION.url);
    expect(configNodeUrl(home, { id: "devleaps", kind: "tenant" })).toMatch(/blob\/release\/tenant\.yaml$/);
  });

  it("keeps the installation's repo for a tempa-api from before the source field", () => {
    expect(configHome({ mode: "git" }, INSTALLATION).url).toBe(INSTALLATION.url);
  });

  it("shows no links when the drafts list did not load", () => {
    expect(configHome(null, INSTALLATION)).toEqual({ managed: false, name: null, url: null, files: null });
  });
});

describe("browsable Git URLs", () => {
  it("drops .git from https and turns SSH remotes of known hosts into https", () => {
    expect(browseUrl("https://gitlab.com/acme/config.git")).toBe("https://gitlab.com/acme/config");
    expect(browseUrl("git@bitbucket.org:acme/config.git")).toBe("https://bitbucket.org/acme/config");
    expect(browseUrl("ssh://git@github.com/acme/config.git")).toBe("https://github.com/acme/config");
    expect(browseUrl("git@git.internal.example.com:acme/config.git")).toBeNull();
  });
});

describe("a tenant without a published config", () => {
  it("is tempa-api's 503 for a node's profile, not any outage", () => {
    expect(noLiveConfig(new ApiError("effective", 503, "no config version has been published yet"))).toBe(
      true,
    );
    expect(noLiveConfig(new ApiError("effective", 503, "no live config"))).toBe(true);
    expect(noLiveConfig(new ApiError("effective", 503, "signing is not configured"))).toBe(false);
    expect(noLiveConfig(new ApiError("effective", 404, "no such node in the live version"))).toBe(false);
  });
});

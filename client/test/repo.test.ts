import { describe, expect, it } from "vitest";

import { pickRemote } from "../src/git.js";
import { normalizeRemote } from "../src/repo.js";

// The same cases as api/tests/test_profile_resolver.py::test_normalize_remote.
describe("normalizeRemote", () => {
  it.each([
    "git@github.com:Devleaps/shop.git",
    "git@github.com:Devleaps/shop",
    "https://github.com/Devleaps/shop.git",
    "https://user:token@github.com/Devleaps/shop",
    "https://user@github.com/Devleaps/shop",
    "ssh://git@github.com/Devleaps/shop.git",
    "ssh://git@github.com:22/Devleaps/shop.git",
    "github.com/Devleaps/shop",
    "  https://github.com/Devleaps/shop/  ",
  ])("%s", (remote) => {
    expect(normalizeRemote(remote)).toBe("github.com/devleaps/shop");
  });

  it.each([null, undefined, "", "not a remote", "/local/path"])("rejects %s", (remote) => {
    expect(normalizeRemote(remote)).toBeNull();
  });

  it("keeps nested paths", () => {
    expect(normalizeRemote("git@gitlab.com:Group/Sub/Repo.git")).toBe("gitlab.com/group/sub/repo");
    expect(normalizeRemote("gitlab.com/Group/Sub/Repo")).toBe("gitlab.com/group/sub/repo");
  });

  // The same cases as api/tests/test_config_repos.py.
  const azure = "dev.azure.com/tokresearch/tok-poc-applications/_git/reder";
  it.each([
    azure,
    `https://${azure}`,
    `https://tokresearch@${azure}`,
    `https://${azure}.git`,
    "git@ssh.dev.azure.com:v3/tokresearch/tok-poc-applications/reder",
    "ssh://git@ssh.dev.azure.com/v3/tokresearch/tok-poc-applications/reder",
    "tokresearch@vs-ssh.visualstudio.com:v3/tokresearch/tok-poc-applications/reder",
    "https://tokresearch.visualstudio.com/tok-poc-applications/_git/reder",
    "https://tokresearch.visualstudio.com/DefaultCollection/tok-poc-applications/_git/reder",
    "https://dev.azure.com/TokResearch/Tok-Poc-Applications/_git/Reder",
  ])("makes Azure DevOps remote %s one repo", (remote) => {
    expect(normalizeRemote(remote)).toBe(azure);
  });

  it("names an Azure repo named like its project in full", () => {
    expect(normalizeRemote("https://dev.azure.com/acme/_git/web")).toBe("dev.azure.com/acme/web/_git/web");
    expect(normalizeRemote("https://dev.azure.com/acme/My%20Project/_git/web")).toBe(
      "dev.azure.com/acme/my%20project/_git/web",
    );
  });
});

describe("pickRemote", () => {
  it("prefers origin, else the first remote", () => {
    expect(pickRemote(["remote.upstream.url git@a:x/y", "remote.origin.url git@b:x/y"])).toEqual({
      name: "origin",
      url: "git@b:x/y",
    });
    expect(pickRemote(["remote.upstream.url git@a:x/y", "remote.fork.url git@b:x/y"])?.name).toBe("upstream");
    expect(pickRemote([])).toBeNull();
  });
});

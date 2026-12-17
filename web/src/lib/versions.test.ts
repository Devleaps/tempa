import { describe, expect, it } from "vitest";
import {
  againstLabel,
  fileSize,
  issueText,
  originLabel,
  parseVersionQuery,
  publishedBy,
  versionName,
  versionOrigin,
  versionsHref,
} from "./versions";

describe("where a version came from", () => {
  it("names each origin tempa-api reports", () => {
    expect(originLabel({ origin: "git", source: "github" })).toBe("Git sync");
    expect(originLabel({ origin: "draft", source: "ui" })).toBe("Draft");
    expect(originLabel({ origin: "pack", source: "ui" })).toBe("Library pack");
    expect(originLabel({ origin: "upload", source: "upload" })).toBe("Upload");
    expect(originLabel({ origin: "import", source: "import" })).toBe("Import from Git");
    expect(originLabel({ origin: "restore", source: "restore" })).toBe("restore");
  });

  it("falls back on the source for a tempa-api from before origin", () => {
    expect(versionOrigin({ source: "git" })).toBe("git");
    expect(versionOrigin({ source: "mcp" })).toBe("draft");
    expect(versionOrigin({ source: "upload" })).toBe("upload");
    expect(versionOrigin({})).toBe("git");
  });

  it("says who published it in words", () => {
    expect(publishedBy("owner@example.com")).toBe("owner@example.com");
    expect(publishedBy("github:octo")).toBe("octo (GitHub push)");
    expect(publishedBy("tempa:catch-up")).toBe("Tempa (catch up)");
    expect(publishedBy(null)).toBe("unknown");
  });
});

describe("a version's short name", () => {
  it("is the short sha of a commit, also with an overlay", () => {
    const sha = "0123456789abcdef0123456789abcdef01234567";
    expect(versionName({ sha, base_sha: sha, source_ref: sha })).toBe("0123456");
    expect(versionName({ sha: `${sha}+abcdef1`, base_sha: sha, source_ref: `${sha}+abcdef1` })).toBe(
      "0123456",
    );
  });

  it("is the first part of a draft or upload id", () => {
    const id = "5f0c2a9e-1b2c-4d5e-8f90-123456789abc";
    expect(versionName({ sha: id, base_sha: null, source_ref: id })).toBe("5f0c2a9e");
    expect(versionName({ sha: "upload-7", base_sha: null })).toBe("upload-7");
  });
});

describe("the Versions page's query", () => {
  it("reads one value per key and drops empty or absurd ones", () => {
    expect(parseVersionQuery({ version: "v1", file: ["a.md", "b.md"], against: " " })).toEqual({
      version: "v1",
      file: "a.md",
      compare: null,
      against: null,
    });
    expect(parseVersionQuery({ compare: "x".repeat(101) }).compare).toBeNull();
  });

  it("builds deep links to a version, one of its files and a compare", () => {
    expect(versionsHref()).toBe("/config/versions");
    expect(versionsHref({ version: "v1", file: "nodes/a b/node.yaml" })).toBe(
      "/config/versions?version=v1&file=nodes%2Fa+b%2Fnode.yaml",
    );
    expect(versionsHref({ compare: "v2", against: "live" })).toBe("/config/versions?compare=v2&against=live");
  });

  it("says what a compare is against", () => {
    expect(againstLabel("live", null)).toBe("the live version");
    expect(againstLabel(null, null)).toBe("the version published before it");
    expect(againstLabel("previous", "abc1234")).toBe("abc1234");
  });
});

describe("small formats", () => {
  it("writes issues and sizes for people", () => {
    expect(issueText({ file: "tenant.yaml", line: 3, message: "bad", level: "warning" })).toBe(
      "tenant.yaml:3: warning: bad",
    );
    expect(issueText("plain")).toBe("plain");
    expect(fileSize(512)).toBe("512 B");
    expect(fileSize(2048)).toBe("2.0 KiB");
  });
});

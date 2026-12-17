import { describe, expect, it } from "vitest";
import type { Profile } from "@/generated";
import { ApiError } from "./api";
import type { ConfigDraft, DraftOrigin, DraftSemantic, RoleBinding } from "./api-types";
import { MAX_UPLOAD_BYTES } from "./bff";
import {
  canOnTenant,
  compareProfiles,
  diffLines,
  draftAccess,
  issueText,
  looksLikePath,
  mayDiscard,
  originLabel,
  originText,
  publishHint,
  semanticLines,
  uploadPackage,
  uploadProblem,
  type UploadXhr,
} from "./drafts";

const why = { node: "devleaps", mode: "open" as const, version: "v" };

function profile(bundles: string[], standards: string[]): Profile {
  const asset = (name: string) => ({ name, content: "", content_hash: "x", why });
  return {
    version: "v",
    issued_at: "",
    expires_at: "",
    tenant: { id: "devleaps", name: "Devleaps" },
    node: { id: "team-platform", path: "devleaps.team-platform", kind: "team" },
    standards: standards.map(asset),
    skills: [],
    commands: [],
    agents: [],
    policies: { bundles: bundles.map((name) => ({ name, why })), default_decision: "ask" },
    mcp: [],
    permissions: { allow: [], ask: [], deny: ["Bash(rm:*)"] },
    settings: {},
    telemetry: { enabled: true, log_prompts: false, log_tool_details: false },
    offline: { allow_tools: [], default_decision: "ask" },
  } as Profile;
}

describe("drafts", () => {
  it("changes and publishes on the tenant node only", () => {
    const owner: RoleBinding[] = [{ node: "devleaps", path: "devleaps", role: "platform_owner" }];
    const nlOwner: RoleBinding[] = [{ node: "opco-nl", path: "devleaps.opco-nl", role: "platform_owner" }];
    const lead: RoleBinding[] = [{ node: "devleaps", path: "devleaps", role: "team_lead" }];
    expect(canOnTenant(owner, "config.publish")).toBe(true);
    expect(canOnTenant(nlOwner, "config.edit")).toBe(false);
    expect(canOnTenant(lead, "config.edit")).toBe(false);
  });

  it("lets standards owners on the tenant change content only (TEMPA-280)", () => {
    const at = (role: RoleBinding["role"], path = "devleaps"): RoleBinding[] => [
      { node: path.split(".").pop()!, path, role },
    ];
    expect(draftAccess(at("platform_owner"))).toBe("all");
    expect(draftAccess(at("standards_owner"))).toBe("content");
    expect(draftAccess(at("standards_owner", "devleaps.opco-nl"))).toBe("none");
    for (const role of ["node_admin", "team_lead", "auditor", "developer"] as const) {
      expect(draftAccess(at(role))).toBe("none");
    }
    expect(canOnTenant(at("standards_owner"), "config.publish")).toBe(false);
  });

  it("lets a content author discard only their own draft", () => {
    const draft = { created_by: "so@example.com" } as ConfigDraft;
    expect(mayDiscard("all", draft, "owner@example.com")).toBe(true);
    expect(mayDiscard("content", draft, "SO@example.com")).toBe(true);
    expect(mayDiscard("content", draft, "other@example.com")).toBe(false);
    expect(mayDiscard("content", draft, undefined)).toBe(false);
    expect(mayDiscard("none", draft, "so@example.com")).toBe(false);
  });

  it("classifies the lines of a unified diff", () => {
    const lines = diffLines("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n c\n\\ No newline at end of file\n");
    expect(lines.map((l) => l.kind)).toEqual(["meta", "meta", "hunk", "del", "add", "context", "meta"]);
    expect(lines[3]!.text).toBe("-a");
  });

  it("says what a change means", () => {
    const semantic: DraftSemantic = {
      nodes: {
        added: ["team-web"],
        removed: [],
        changed: [
          {
            node: "team-platform",
            path: "devleaps.team-platform",
            fields: [],
            settings: { added: [], removed: ["commands"], changed: ["policies"] },
          },
        ],
      },
      tenant: [],
      assets: { standard: { added: ["nextjs"], removed: [], changed: [] } },
      steps_changed: false,
    };
    expect(semanticLines(semantic)).toEqual([
      "Nodes added: team-web",
      "team-platform: settings removed commands; settings changed policies",
      "standards added: nextjs",
    ]);
  });

  it("compares the draft's profile with live's", () => {
    const rows = compareProfiles(
      profile(["universal"], ["git", "next"]),
      profile(["universal", "py"], ["git"]),
    );
    const bundles = rows.find((r) => r.label === "Policy bundles")!;
    expect(bundles).toMatchObject({ added: [], removed: ["py"] });
    expect(rows.find((r) => r.label === "Standards")).toMatchObject({ added: ["next"], removed: [] });
    // A node new in the draft: everything is added.
    const fresh = compareProfiles(profile(["universal"], []), null);
    expect(fresh.find((r) => r.label === "Policy bundles")).toMatchObject({ added: ["universal"], live: [] });
    expect(compareProfiles(null, profile([], [])).find((r) => r.label === "Deny")).toMatchObject({
      removed: ["Bash(rm:*)"],
    });
  });

  it("shows a draft that makes the node fail closed (TEMPA-294)", () => {
    const live = profile([], []);
    const closed = { ...live, offline: { allow_tools: [], default_decision: "deny" } } as Profile;
    expect(compareProfiles(closed, live).find((r) => r.label === "Fail mode")).toMatchObject({
      draft: ["closed"],
      live: ["ask"],
      added: ["closed"],
      removed: ["ask"],
    });
  });

  it("explains issues, paths and the publish button", () => {
    expect(issueText({ file: "tenant.yaml", line: 3, message: "bad", level: "error" })).toBe(
      "tenant.yaml:3: bad",
    );
    expect(issueText({ file: "x", message: "hm", level: "warning" })).toBe("x: warning: hm");
    expect(looksLikePath("standards/new.md")).toBe(true);
    for (const bad of ["", "/abs", "../x", "a//b", "a/./b", "a\\b"])
      expect(looksLikePath(bad), bad).toBe(false);
    const draft = { publish: { allowed: false, action: "rebase", reason: "rebase it first" } } as ConfigDraft;
    expect(publishHint(draft)).toBe("rebase it first");
  });
});

describe("config packages (TEMPA-082)", () => {
  it("checks a chosen file before uploading it", () => {
    expect(uploadProblem({ name: "config.zip", size: 10 })).toBeNull();
    expect(uploadProblem({ name: "Config.TAR.GZ", size: 10 })).toBeNull();
    expect(uploadProblem({ name: "config.tgz", size: 10 })).toBeNull();
    expect(uploadProblem({ name: "config.rar", size: 10 })).toMatch(/\.zip or \.tar\.gz/);
    expect(uploadProblem({ name: "config.zip", size: 0 })).toBe("The file is empty.");
    expect(uploadProblem({ name: "config.zip", size: MAX_UPLOAD_BYTES + 1 })).toBe(
      "The file is larger than 50 MiB.",
    );
  });

  it("says where an upload draft came from", () => {
    const origin: DraftOrigin = {
      source: "upload",
      filename: "config.tar.gz",
      sha256: `sha256:${"ab".repeat(32)}`,
      size: 3 * 1024,
      format: "tar.gz",
      stripped: "tempa-config",
      skipped: 2,
    };
    expect(originText(origin)).toBe(
      "Uploaded from config.tar.gz (tar.gz, 3.0 KiB, folder tempa-config/ stripped, 2 metadata entries " +
        "left out), sha256:abababababab…",
    );
    expect(originText({ ...origin, stripped: null, skipped: 0, size: 900, format: "zip" })).toBe(
      "Uploaded from config.tar.gz (zip, 900 B), sha256:abababababab…",
    );
    expect(originLabel(origin)).toBe("uploaded config.tar.gz");
  });

  it("says which library pack a draft subscribes to or updates (TEMPA-118)", () => {
    const origin = { source: "pack", kind: "update", pack: "web-basics", version: "1.1.0" } as const;
    expect(originText(origin)).toBe(
      "Updates to the library pack web-basics 1.1.0. Files under packs/ change only through the pack.",
    );
    expect(originLabel(origin)).toBe("update web-basics 1.1.0");
    const initial = {
      source: "partner",
      kind: "initial",
      partner: "devleaps",
      packs: [
        { pack: "web-basics", version: "1.0.0" },
        { pack: "python-basics", version: "1.1.0" },
      ],
    } as const;
    expect(originLabel({ ...initial, packs: [...initial.packs] })).toBe("initial setup from devleaps");
    expect(originText({ ...initial, packs: [...initial.packs] })).toMatch(
      /^The first config of this tenant with the default packs of its partner devleaps: web-basics 1.0.0, python-basics 1.1.0\./,
    );
    const baseline = {
      source: "installation",
      kind: "initial",
      packs: [{ pack: "tempa-baseline", version: "1.1.0" }],
    } as const;
    expect(originLabel({ ...baseline, packs: [...baseline.packs] })).toBe("initial setup");
    expect(originText({ ...baseline, packs: [...baseline.packs] })).toMatch(
      /^The first config of this tenant with Tempa's baseline packs: tempa-baseline 1.1.0\./,
    );
    const semantic: DraftSemantic = {
      nodes: { added: [], removed: [], changed: [] },
      tenant: [],
      assets: {},
      steps_changed: false,
      packs: {
        added: ["web-basics"],
        removed: [],
        changed: [{ pack: "python", from: "1.0.0", to: "1.1.0" }],
      },
    };
    expect(semanticLines(semantic)).toEqual([
      "Library packs added: web-basics",
      "Library pack python: 1.0.0 → 1.1.0",
    ]);
  });

  function fakeXhr(status: number, body: unknown) {
    const sent: { url?: string; headers: Record<string, string>; body?: Blob } = { headers: {} };
    const xhr: UploadXhr = {
      status,
      responseText: JSON.stringify(body),
      upload: { onprogress: null },
      onload: null,
      onerror: null,
      open: (_method, url) => {
        sent.url = url;
      },
      setRequestHeader: (name, value) => {
        sent.headers[name] = value;
      },
      send: (file) => {
        sent.body = file;
        xhr.upload.onprogress?.({ loaded: 5, total: 10, lengthComputable: true });
        xhr.onload?.();
      },
    };
    return { xhr, sent };
  }

  it("uploads through the BFF proxy with progress and answers the draft", async () => {
    const { xhr, sent } = fakeXhr(201, { id: "d-1", title: "Upload config.zip" });
    const progress: number[] = [];
    const file = Object.assign(new Blob(["PK"]), { name: "config.zip" });
    const draft = await uploadPackage(file, {
      title: " New tree ",
      onProgress: (f) => progress.push(f),
      xhr: () => xhr,
    });
    expect(draft.id).toBe("d-1");
    expect(sent.url).toBe("/api/tempa/v1/config/uploads?filename=config.zip&title=New+tree");
    expect(sent.headers["content-type"]).toBe("application/octet-stream");
    expect(sent.body).toBe(file);
    expect(progress).toEqual([0.5, 1]);
  });

  it("turns a refusal into an ApiError with tempa-api's detail", async () => {
    const { xhr } = fakeXhr(422, { detail: "the package was refused: a '..' in a path" });
    const file = Object.assign(new Blob(["x"]), { name: "evil.zip" });
    const failure = await uploadPackage(file, { xhr: () => xhr }).catch((e: unknown) => e);
    expect(failure).toBeInstanceOf(ApiError);
    expect((failure as ApiError).status).toBe(422);
    expect((failure as ApiError).detail).toBe("the package was refused: a '..' in a path");
  });
});

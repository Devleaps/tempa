// From a commit to its sessions in the CLI (docs/telemetry.md "From a commit to its sessions"), against real git
// repos: which commits a session is linked to and how, which stay unlinked, and what is reported of a pull request.
import { execFileSync } from "node:child_process";
import { appendFileSync, existsSync, mkdirSync, readFileSync, utimesSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { setImmediate } from "node:timers/promises";
import { afterEach, describe, expect, it } from "vitest";

import type { Profile } from "../src/generated/index.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { CLAUDE_CODE_TOOLS, normaliseTool } from "../src/harness/tools.js";
import { CLAUDE_CODE_HOOK, handleHook } from "../src/hook/handler.js";
import { normalizeRemote } from "../src/repo.js";
import { readCalls } from "../src/trail/calls.js";
import { baseBranch, createdPullRequest } from "../src/trail/capture.js";
import type { Report } from "../src/trail/store.js";
import { loginId, queuedReports, shiftReports } from "../src/trail/store.js";
import { work } from "../src/trail/worker.js";
import type { FakeRequest } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const GITHUB = "https://github.com/Devleaps/shop.git";
const AZURE = "git@ssh.dev.azure.com:v3/example/Web%20Shop/shop";

interface Link {
  sha: string;
  how: string;
  source_sha?: string;
  files_matched?: number;
  files_changed?: number;
  branch?: string;
  patch_id?: string;
  part_seq?: number;
}

function setup(origin = GITHUB) {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const why = { node: "devleaps.team-platform", mode: "open" as const, version: "v1" };
  const settings = { ...makeProfile(ctx.clock.now).settings, decision_trail: { value: true, why } };
  const profile: Partial<Profile> = { version: "v1", settings, repo: normalizeRemote(origin) as string };
  const posted: { links: Record<string, unknown>[]; pulls: Record<string, unknown>[] } = {
    links: [],
    pulls: [],
  };
  const answer: { links?: { status: number; json: unknown } } = {};
  const take = (into: Record<string, unknown>[]) => (req: FakeRequest) => {
    if (answer.links) return answer.links;
    into.push(JSON.parse(req.body) as Record<string, unknown>);
    return { status: 201, json: { created: 1 } };
  };
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, profile) });
  cp.extra["POST /v1/heartbeat"] = () => ({ json: {} });
  cp.extra["POST /v1/session-trails"] = (req) => {
    const { session_id, seq } = JSON.parse(req.body) as Record<string, unknown>;
    return { status: 201, json: { session_id, seq } };
  };
  cp.extra["POST /v1/decision-trails"] = () => ({ status: 201, json: {} });
  cp.extra["POST /v1/session-trails/commits"] = take(posted.links);
  cp.extra["POST /v1/decision-trails/commits"] = take(posted.pulls);
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir("tempa-shop-"), { origin });
  const transcripts = join(tempDir(), "projects", "shop");
  mkdirSync(transcripts, { recursive: true });
  let calls = 0;

  const t = {
    ctx,
    repo,
    posted,
    answer,
    /** Git as it runs at the test's own time, which is what the reflog then says. */
    git: (...args: string[]) => {
      const date = `${Math.floor(ctx.clock.now / 1000)} +0000`;
      const env = { ...process.env, GIT_COMMITTER_DATE: date, GIT_AUTHOR_DATE: date, GIT_EDITOR: "true" };
      const who = ["-c", "user.name=Robin Example", "-c", "user.email=robin@example.com"];
      return execFileSync("git", ["-C", repo, ...who, "-c", "commit.gpgsign=false", ...args], {
        encoding: "utf8",
        env,
        stdio: ["ignore", "pipe", "pipe"],
      }).trim();
    },
    head: () => t.git("rev-parse", "HEAD"),
    later: (seconds: number) => {
      ctx.clock.now += seconds * 1000;
    },
    /** Write a file at the test's own time. */
    write: (path: string, text: string) => {
      const full = join(repo, path);
      mkdirSync(dirname(full), { recursive: true });
      writeFileSync(full, text);
      utimesSync(full, new Date(ctx.clock.now), new Date(ctx.clock.now));
    },
    /** A person commits everything there is, without an agent. */
    commit: (message: string) => {
      t.later(60);
      t.git("add", "-A");
      t.git("commit", "-m", message);
      return t.head();
    },
    session: (id = "sess-1") => {
      const path = join(transcripts, `${id}.jsonl`);
      const record = (type: string, content: unknown) =>
        appendFileSync(
          path,
          `${JSON.stringify({ type, cwd: repo, timestamp: new Date(ctx.clock.now).toISOString(), message: { content } })}\n`,
        );
      const hook = (event: string, more: Partial<HookPayload> = {}) => {
        t.later(1);
        const payload = { hook_event_name: event, session_id: id, cwd: repo, transcript_path: path, ...more };
        return handleHook(ctx, payload, CLAUDE_CODE_HOOK);
      };
      const s = {
        hook,
        start: async () => {
          await hook("SessionStart", { source: "startup" });
          await hook("UserPromptSubmit", { prompt: "go" });
        },
        /** A tool call that does `act`, with its output. */
        call: (name: string, input: Record<string, unknown>, act: () => string | void, failed = false) => {
          const call = `toolu_${(calls += 1)}`;
          t.later(5);
          record("assistant", [{ type: "tool_use", id: call, name, input }]);
          t.later(2);
          const output = act() ?? "";
          t.later(2);
          record("user", [
            {
              type: "tool_result",
              tool_use_id: call,
              content: output,
              ...(failed ? { is_error: true } : {}),
            },
          ]);
          return output;
        },
        edit: (path: string, text: string) =>
          void s.call("Write", { file_path: join(repo, path), content: text }, () => t.write(path, text)),
        /** The agent commits what there is. */
        commit: (message: string, command = `git commit -am "${message}"`) => {
          s.call("Bash", { command }, () => {
            t.git("add", "-A");
            return t.git("commit", "-m", message);
          });
          return t.head();
        },
        /** Any shell command that runs git. */
        git: (...args: string[]) =>
          s.call("Bash", { command: `git ${args.join(" ")}` }, () => t.git(...args)),
        stop: async () => {
          await hook("Stop");
          await t.work();
        },
      };
      return s;
    },
    work: () => work(ctx, 0),
    links: (session = "sess-1") =>
      posted.links
        .filter((body) => body.session_id === session)
        .flatMap((body) => body.commits as Link[])
        .map(({ sha, how }) => [sha, how]),
    link: (sha: string) =>
      posted.links.flatMap((body) => body.commits as Link[]).find((link) => link.sha === sha),
  };
  t.write("README.md", "shop\n");
  t.git("checkout", "-B", "main");
  t.commit("start");
  t.git("update-ref", "refs/remotes/origin/main", "HEAD");
  t.git("checkout", "-b", "45-invoice");
  t.later(60);
  return t;
}

afterEach(async () => {
  await setImmediate(); // git and files are synchronous here: let the worker answer vitest in between
});

describe("a session's commits", () => {
  it("are linked by the tool call that made them, each session on the branch to its own", async () => {
    const t = setup();
    const [one, two] = [t.session("sess-1"), t.session("sess-2")];
    await one.start();
    await two.start();
    one.edit("total.ts", "1\n");
    const first = one.commit("total");
    two.edit("tax.ts", "2\n");
    const second = two.commit("tax");
    await one.stop();
    await two.stop();
    expect(t.links("sess-1")).toEqual([[first, "tool_call"]]);
    expect(t.links("sess-2")).toEqual([[second, "tool_call"]]);
    expect(t.posted.links[0]).toMatchObject({ repo: GITHUB, harness: "claude-code" });
    expect(t.link(first)).toMatchObject({
      branch: "45-invoice",
      patch_id: expect.stringMatching(/^[0-9a-f]{40}$/),
    });
    expect(JSON.stringify(t.posted.links)).not.toMatch(/total|Robin|robin@/); // no message, no author
  });

  it("are found when they say nothing, and when a script makes them", async () => {
    const t = setup();
    const s = t.session();
    await s.start();
    s.edit("a.ts", "1\n");
    s.call("Bash", { command: "git add -A && git commit -q -m quiet" }, () => {
      t.git("add", "-A");
      t.git("commit", "-q", "-m", "quiet");
    });
    const quiet = t.head();
    s.edit("a.ts", "2\n");
    const scripted = s.commit("release", "make release");
    await s.stop();
    expect(t.links()).toEqual([
      [quiet, "tool_call"],
      [scripted, "tool_call"],
    ]);
  });

  it("stay a person's own when a call of the agent only ran at the same time", async () => {
    const t = setup();
    const s = t.session();
    await s.start();
    t.write("mine.ts", "by hand\n");
    s.call("Bash", { command: "pnpm test" }, () => void t.commit("by hand"));
    t.write("mine.ts", "by hand again\n");
    s.call("Bash", { command: "git commit -m x" }, () => void t.commit("meanwhile"), true);
    await s.stop();
    expect(t.posted.links).toEqual([]);
  });

  it("in another checkout are linked under that repo", async () => {
    const t = setup();
    const other = setup("https://github.com/Devleaps/shop-api.git");
    const s = t.session();
    await s.start();
    other.ctx.clock.now = t.ctx.clock.now;
    other.write("api.ts", "1\n");
    s.call("Bash", { command: `cd "${other.repo}" && git commit -am api` }, () => {
      other.ctx.clock.now = t.ctx.clock.now;
      other.git("add", "-A");
      return other.git("commit", "-m", "api");
    });
    await s.stop();
    expect(t.posted.links).toMatchObject([
      {
        repo: "https://github.com/Devleaps/shop-api.git",
        commits: [{ sha: other.head(), how: "tool_call" }],
      },
    ]);
  });
});

describe("a commit by hand", () => {
  it("of what the session left is linked by content, and says how much of it matches", async () => {
    const t = setup();
    const s = t.session();
    await s.start();
    s.edit("total.ts", "by the agent\n");
    await s.stop();
    t.later(60);
    t.write("mine.ts", "by hand\n");
    const sha = t.commit("both");
    await t.work();
    expect(t.link(sha)).toMatchObject({ how: "content", files_matched: 1, files_changed: 2 });
  });

  it("is not linked when the person changed the file first, or never touched the agent's files", async () => {
    const t = setup();
    const s = t.session();
    await s.start();
    s.edit("total.ts", "by the agent\n");
    await s.stop();
    t.later(60);
    t.write("total.ts", "by the agent, and then by hand\n");
    t.commit("changed");
    t.write("mine.ts", "by hand\n");
    t.commit("own work");
    await t.work();
    expect(t.posted.links).toEqual([]);
  });

  it("is still linked to an earlier turn when the session went on with the file", async () => {
    const t = setup();
    const s = t.session();
    await s.start();
    s.edit("total.ts", "one\n");
    await s.stop();
    const sha = t.commit("one");
    s.edit("total.ts", "two\n");
    await s.stop();
    expect(t.links()).toEqual([[sha, "content"]]);
  });

  it("is not linked to a file that somebody wrote after the turn, before it was read", async () => {
    const t = setup();
    const s = t.session();
    await s.start();
    s.edit("total.ts", "by the agent\n");
    await s.hook("Stop");
    t.later(60);
    t.write("total.ts", "by hand\n");
    t.commit("by hand");
    await t.work();
    expect(t.posted.links).toEqual([]);
  });
});

describe("history that is rewritten", () => {
  async function linked() {
    const t = setup();
    const s = t.session();
    await s.start();
    s.edit("total.ts", "1\n");
    const sha = s.commit("total");
    await s.stop();
    t.git("checkout", "main");
    t.write("other.ts", "main went on\n");
    t.commit("other");
    t.git("checkout", "45-invoice");
    t.later(60);
    return { t, s, sha };
  }

  it("keeps the link of a commit a person rebased, cherry-picked or reworded", async () => {
    const { t, sha } = await linked();
    t.git("rebase", "main");
    const rebased = t.head();
    t.later(60);
    t.git("commit", "--amend", "-m", "another message");
    const reworded = t.head();
    t.later(60);
    t.git("checkout", "-b", "release", "main");
    t.git("cherry-pick", sha);
    const picked = t.head();
    await t.work();
    for (const copy of [rebased, reworded, picked])
      expect(t.link(copy)).toMatchObject({ how: "same_change", source_sha: sha });
  });

  it("does not link a commit a person amended with changes of their own", async () => {
    const { t, sha } = await linked();
    t.write("total.ts", "1, and more by hand\n");
    t.git("commit", "-a", "--amend", "-m", "total");
    await t.work();
    expect(t.links()).toEqual([[sha, "tool_call"]]);
  });

  it("links what the agent amended itself", async () => {
    const { t, s } = await linked();
    s.edit("total.ts", "2\n");
    s.git("commit", "-a", "--amend", "-m", "total");
    await s.stop();
    expect(t.link(t.head())).toMatchObject({ how: "tool_call" });
  });

  it("does not hand a person's commits to the agent that rebased them", async () => {
    const t = setup();
    t.write("mine.ts", "by hand\n");
    t.commit("by hand");
    t.git("checkout", "main");
    t.write("other.ts", "main went on\n");
    t.commit("other");
    t.git("checkout", "45-invoice");
    const s = t.session();
    await s.start();
    s.git("rebase", "main");
    s.git("merge", "main");
    await s.stop();
    expect(t.posted.links).toEqual([]);
  });
});

describe("a pull request", () => {
  /** A session with two commits, of which one by hand, and a pull request that was pushed. */
  async function opened(origin = GITHUB) {
    const t = setup(origin);
    const s = t.session();
    await s.start();
    s.edit("total.ts", "1\n");
    const first = s.commit("total");
    t.write("mine.ts", "by hand\n");
    const second = t.commit("by hand");
    t.git("update-ref", "refs/remotes/origin/45-invoice", "HEAD");
    const azure = origin === AZURE;
    const command = azure
      ? "az repos pr create --target-branch main --output json"
      : "gh pr create --fill --base main";
    const output = azure
      ? JSON.stringify({ pullRequestId: 12, targetRefName: "refs/heads/main", repository: { webUrl: null } })
      : "https://github.com/Devleaps/shop/pull/12";
    await s.hook("PostToolUse", {
      tool_name: "Bash",
      tool_input: { command },
      tool_response: { stdout: output, stderr: "" },
    });
    await s.stop();
    return { t, s, first, second };
  }

  const pushed = (t: ReturnType<typeof setup>) => {
    t.git("update-ref", "refs/remotes/origin/45-invoice", "45-invoice");
  };
  /** Somebody merges on the host, and this person fetches. */
  const merge = (t: ReturnType<typeof setup>, ...commands: string[][]) => {
    t.later(60);
    t.git("checkout", "main");
    t.write("other.ts", "main went on\n");
    t.commit("other");
    for (const command of commands) t.git(...command);
    t.git("update-ref", "refs/remotes/origin/main", "main");
    return t.head();
  };
  const merged = (t: ReturnType<typeof setup>) => t.posted.pulls.filter((body) => body.kind === "merged");

  it("reports the commits on its branch, also the ones no session made", async () => {
    const { t, first, second } = await opened();
    expect(t.posted.pulls).toMatchObject([
      {
        ...{ repo: GITHUB, pr_number: 12, harness: "claude-code", kind: "commits", base: "main" },
        ...{ head_sha: second, truncated: false },
        commits: [
          { sha: first, merge: false },
          { sha: second, merge: false },
        ],
      },
    ]);
    await t.work();
    expect(t.posted.pulls).toHaveLength(1); // nothing new, nothing sent
  });

  it("reports its commits again after a later push", async () => {
    const { t, first, second } = await opened();
    t.write("mine.ts", "more by hand\n");
    const third = t.commit("more");
    await t.work();
    expect(t.posted.pulls).toHaveLength(1); // not pushed yet
    pushed(t);
    await t.work();
    const commits = t.posted.pulls.at(-1)?.commits as Link[];
    expect(commits.map(({ sha }) => sha)).toEqual([first, second, third]);
  });

  it("reports the squash commit it was merged as", async () => {
    const { t, second } = await opened();
    const sha = merge(t, ["merge", "--squash", "45-invoice"], ["commit", "-m", "total (#12)"]);
    await t.work();
    expect(merged(t)).toMatchObject([{ how: "squash", head_sha: second, commits: [{ sha }] }]);
    await t.work();
    expect(merged(t)).toHaveLength(1);
  });

  it("reports the merge commit it was merged with", async () => {
    const { t } = await opened();
    const sha = merge(t, ["merge", "--no-ff", "-m", "merge #12", "45-invoice"]);
    await t.work();
    expect(merged(t)).toMatchObject([{ how: "merge", commits: [{ sha }] }]);
  });

  it("reports each commit it was rebased into, with the commit it came from", async () => {
    const { t, first, second } = await opened();
    const last = merge(t, ["cherry-pick", first, second]);
    await t.work();
    const before = t.git("rev-parse", "main~1");
    expect(merged(t)).toMatchObject([
      {
        how: "rebase",
        commits: [
          { sha: before, source_sha: first },
          { sha: last, source_sha: second },
        ],
      },
    ]);
  });

  it("is not called merged when the base branch only got something else", async () => {
    const { t } = await opened();
    merge(t);
    await t.work();
    expect(merged(t)).toEqual([]);
  });

  it("in Azure DevOps is found by the number az answers, whatever form the remote has", async () => {
    const { t } = await opened(AZURE);
    expect(t.posted.pulls).toMatchObject([{ repo: AZURE, pr_number: 12, base: "main" }]);
    const https = "https://example@dev.azure.com/example/Web%20Shop/_git/shop";
    expect(normalizeRemote(AZURE)).toBe(normalizeRemote(https));
  });
});

describe("reports", () => {
  async function one(answer: { status: number; json: unknown }) {
    const t = setup();
    const s = t.session();
    await s.start();
    s.edit("a.ts", "1\n");
    s.commit("a");
    t.answer.links = answer;
    await s.stop();
    return t;
  }

  it.each([
    [404, "an older server"],
    [409, "a server that has no trail of the session yet"],
    [503, "a server that is down"],
  ])("wait after a %d (%s), and arrive later", async (status) => {
    const t = await one({ status, json: { detail: "no", code: "unknown_trail" } });
    expect(queuedReports(t.ctx)).toHaveLength(1);
    const text = readFileSync(queuedReports(t.ctx)[0] as string, "utf8");
    expect(text).not.toContain("a.ts");
    delete t.answer.links;
    await t.work();
    expect(t.posted.links).toEqual([]); // not before its pause is over
    t.later(3600);
    await t.work();
    expect(t.posted.links).toHaveLength(1);
    expect(queuedReports(t.ctx)).toEqual([]);
  });

  it("say up to which part of the session the trail covers the commit, also when the parts are renumbered", async () => {
    const t = await one({ status: 503, json: {} });
    const [file] = queuedReports(t.ctx) as [string];
    const read = () => JSON.parse(readFileSync(file, "utf8")) as Report & { body: { commits: Link[] } };
    const { session, login, user, body } = read();
    expect(body.commits[0]?.part_seq).toBe(1);
    shiftReports(t.ctx, session, loginId(login, user), 4);
    shiftReports(t.ctx, "another session", loginId(login, user), 4);
    expect(read().body.commits[0]?.part_seq).toBe(5);
  });

  it("are dropped when the trail is off for the repo", async () => {
    const t = await one({ status: 409, json: { detail: "off", code: "trail_off" } });
    expect(queuedReports(t.ctx)).toEqual([]);
  });

  it("leave nothing in the repo", async () => {
    const t = setup();
    const s = t.session();
    await s.start();
    s.edit("a.ts", "1\n");
    s.commit("a");
    const before = t.git("log", "-1", "--format=%H %B");
    await s.stop();
    expect(t.git("log", "-1", "--format=%H %B")).toBe(before);
    expect(t.git("for-each-ref", "refs/notes")).toBe("");
    expect(existsSync(join(t.repo, ".git", "hooks", "post-commit"))).toBe(false);
  });
});

describe("what a transcript says", () => {
  const at = "2026-12-01T10:00:00.000Z";
  const end = "2026-12-01T10:00:05.000Z";
  const sha = "abc1234";
  const read = (...records: unknown[]) =>
    readCalls(
      records.map((record) => JSON.stringify(record)),
      {},
    );

  it("is read from Codex's and Copilot's records too", () => {
    const codex = read(
      {
        timestamp: at,
        payload: {
          ...{ type: "function_call", name: "shell", call_id: "c1" },
          arguments: JSON.stringify({ command: ["bash", "-lc", "git commit -m x"], workdir: "/repo" }),
        },
      },
      {
        timestamp: end,
        payload: { type: "function_call_output", call_id: "c1", output: `[main ${sha}] x\n` },
      },
    );
    const copilot = read(
      {
        timestamp: at,
        data: { toolCallId: "p1", toolName: "bash", arguments: { command: "git -C /repo commit -m x" } },
      },
      {
        timestamp: end,
        data: { toolCallId: "p1", success: true, result: { content: `[main ${sha}] x\n1 file` } },
      },
    );
    const call = { from: Date.parse(at), to: Date.parse(end), commits: true, failed: false, ids: [sha] };
    expect(codex.ended).toEqual([{ ...call, dirs: ["/repo"] }]);
    expect(copilot.ended).toEqual([{ ...call, dirs: ["/repo"] }]);
  });

  it("names the files of an edit and of a patch, not of a read", () => {
    const patch = "*** Begin Patch\n*** Update File: src/a.ts\n+x\n*** End Patch";
    const seen = read(
      {
        timestamp: at,
        payload: { type: "custom_tool_call", name: "apply_patch", call_id: "c1", input: patch },
      },
      { timestamp: at, data: { toolCallId: "p1", toolName: "create", arguments: { path: "/repo/b.ts" } } },
      { timestamp: at, data: { toolCallId: "p2", toolName: "view", arguments: { path: "/repo/c.ts" } } },
    );
    expect(seen.edits.map(({ path }) => path)).toEqual(["src/a.ts", "/repo/b.ts"]);
  });

  it("survives a command that is made to be slow to read", () => {
    const command = "git ".repeat(200_000);
    const started = performance.now();
    read({
      timestamp: at,
      message: { content: [{ type: "tool_use", id: "1", name: "Bash", input: { command } }] },
    });
    expect(performance.now() - started).toBeLessThan(2000);
  });
});

describe("a pull request an agent creates in Azure DevOps", () => {
  const repo = "dev.azure.com/example/shop/_git/shop";
  const bash = (command: string) => normaliseTool(CLAUDE_CODE_TOOLS, "Bash", { command });
  const url = `https://${repo}/pullrequest/12`;

  it("is known from az, from the MCP server and from its address", () => {
    const az = bash("az repos pr create --title x --target-branch develop");
    expect(createdPullRequest(az, { stdout: '{\n  "pullRequestId": 12\n}' }, repo)).toEqual({
      number: 12,
      url,
    });
    expect(baseBranch(az)).toBe("develop");
    const mcp = normaliseTool(CLAUDE_CODE_TOOLS, "mcp__ado__repo_create_pull_request", {
      targetRefName: "refs/heads/main",
    });
    const response = [{ type: "text", text: JSON.stringify({ pullRequestId: 12 }) }];
    expect(createdPullRequest(mcp, response, repo)).toEqual({ number: 12, url });
    expect(baseBranch(mcp)).toBe("main");
    expect(createdPullRequest(az, { stdout: `created ${url}` }, null)).toEqual({ number: 12, url });
  });

  it("is not made up from a number in another host's answer or another command", () => {
    const answer = { stdout: '{"pullRequestId": 12}' };
    expect(createdPullRequest(bash("az repos pr create"), answer, "github.com/devleaps/shop")).toBe(
      undefined,
    );
    expect(createdPullRequest(bash("az repos pr show --id 12"), answer, repo)).toBe(undefined);
  });
});

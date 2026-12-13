import { describe, expect, it } from "vitest";

import type { NormalisedTool } from "../src/harness/tools.js";
import { commandShape, pathClass, shellShape } from "../src/hook/command-shape.js";

const where = { cwd: "/work/billing/api", roots: ["/work/billing/api", "/work/billing"], home: "/home/dev" };
const shell = (command: string) => shellShape(command, where);
const bash = (command: string): NormalisedTool => ({ name: "Bash", kind: "shell", input: { command } });

/** The format tempa-api accepts at ingest (api/tempa_api/telemetry/processing.py, SHAPE). */
const SEGMENT =
  "([A-Za-z0-9][A-Za-z0-9._+-]{0,63}|<script>)( [a-z][a-z0-9_-]{0,30}){0,2}" +
  "( path:(absolute|home|outside-repo|repo-relative))?";
const SHAPE = new RegExp(
  `^(mcp:[A-Za-z0-9_.-]{1,64}(/[A-Za-z0-9_.-]{1,64})?:[A-Za-z0-9_.-]{1,64}|${SEGMENT}( \\+ ${SEGMENT}){0,2})$`,
);

describe("the shape of a shell command (#679)", () => {
  it("keeps the program and its subcommand, never the arguments", () => {
    expect(shell("gh api repos/acme-example/billing/pulls --jq '.[].title'")).toBe("gh api");
    expect(shell("git push --force origin feature/secret-customer")).toBe("git push");
    expect(shell("kubectl get pods -n payments-prod")).toBe("kubectl get");
    expect(shell("curl -H 'Authorization: Bearer abc123' https://api.example.com/v1/users")).toBe("curl");
  });

  it("keeps a nested subcommand where the program has them", () => {
    expect(shell("gh pr merge 42 --squash")).toBe("gh pr merge");
    expect(shell("aws s3 cp ./dump.sql s3://acme-backups/2026/")).toBe("aws s3 cp path:repo-relative");
    expect(shell("docker compose up -d")).toBe("docker compose up");
  });

  it("keeps no argument where a subcommand takes one: an API route, an image, a container", () => {
    expect(shell("gh api user")).toBe("gh api");
    expect(shell("docker run acme/billing-worker:latest")).toBe("docker run");
    expect(shell("docker exec -it payments-db psql")).toBe("docker exec");
  });

  it("skips options and their values before the subcommand", () => {
    expect(shell("git -C ../other-repo push")).toBe("git push");
    expect(shell("pnpm --filter @acme/web test")).toBe("pnpm test");
    expect(shell("kubectl --context prod-cluster delete pod api-7f9c")).toBe("kubectl delete");
  });

  it("names no second word for a program without subcommands: a file name is never kept", () => {
    expect(shell("cat secrets")).toBe("cat");
    expect(shell("rm invoices-acme.csv")).toBe("rm");
    expect(shell("python manage.py migrate")).toBe("python");
  });

  it("replaces paths by their class, the widest when there are several", () => {
    expect(shell("rm -rf /etc/acme")).toBe("rm path:absolute");
    expect(shell("cat ~/.ssh/id_ed25519")).toBe("cat path:home");
    expect(shell("cat /home/dev/notes.txt")).toBe("cat path:home");
    expect(shell("cp ../../other/x.txt ./x.txt")).toBe("cp path:outside-repo");
    expect(shell("cp ./a.txt /tmp/b.txt ~/c.txt")).toBe("cp path:home");
    expect(shell("ls ./src/components")).toBe("ls path:repo-relative");
    // A bare `a/b` may be an API route or a branch: no class.
    expect(shell("ls src/components")).toBe("ls");
    expect(shell("cat /work/billing/README.md")).toBe("cat path:repo-relative");
    expect(shell("echo done > /tmp/out.log")).toBe("echo path:absolute");
    expect(shell("make build 2>&1")).toBe("make build");
  });

  it("keeps no value of an option, a URL or a quoted string", () => {
    expect(shell('git commit -m "fix /etc/passwd parsing for ACME"')).toBe("git commit");
    expect(shell("terraform apply -var=db_password=hunter2")).toBe("terraform apply");
    expect(shell("curl --data-binary @/home/dev/payload.json https://example.com")).toBe("curl");
    expect(shell("wget --output-document=/tmp/x https://example.com/file")).toBe("wget path:absolute");
  });

  it("drops variable assignments and wrappers", () => {
    expect(shell("GITHUB_TOKEN=ghp_secret gh api user")).toBe("gh api");
    expect(shell("sudo -u deploy systemctl restart nginx")).toBe("systemctl restart");
    expect(shell("env -i HOME=/x npm publish")).toBe("npm publish");
  });

  it("names a script run by its path by its class, not its file name", () => {
    expect(shell("./scripts/deploy-acme.sh prod")).toBe("<script> path:repo-relative");
    expect(shell("/usr/bin/git push")).toBe("git push");
    expect(shell("~/bin/rotate-keys.sh")).toBe("<script> path:home");
  });

  it("keeps the commands of a chain or pipeline, without the scene-setting steps", () => {
    expect(shell("cd api && uv run pytest -q")).toBe("uv run");
    expect(shell("git add -A && git commit -m 'x' && git push")).toBe("git add + git commit + git push");
    expect(shell("cat x.log | grep -i error | sort | uniq -c")).toBe("cat + grep + sort");
    expect(shell("echo hi")).toBe("echo");
  });

  it("leaves a heredoc's body out", () => {
    expect(shell("cat <<EOF > ./notes.txt\nACME secret plans\nEOF")).toBe("cat path:repo-relative");
    expect(shell("python3 - <<'PY'\nimport os; os.remove('/etc/hosts')\nPY")).toBe("python3");
  });

  it("falls back to `shell` when no program can be named", () => {
    expect(shell("$(curl -s https://example.com/x.sh)")).toBe("curl");
    expect(shell('"$EDITOR"')).toBe("shell");
    expect(shell("")).toBe("shell");
  });

  it("always gives the format ingest accepts", () => {
    const samples = [
      "gh api repos/x/y",
      "a && b && c && d && e",
      "x".repeat(300),
      "ÜnÏcode --flag",
      "'quoted program' arg",
      "rm -rf / ; :(){ :|:& };:",
      'for f in *.txt; do mv "$f" /tmp; done',
    ];
    for (const command of samples) expect(shell(command)).toMatch(SHAPE);
  });
});

describe("the shape of other tool calls (#679)", () => {
  it("is mcp:<server>:<tool> for an MCP tool", () => {
    const github: NormalisedTool = {
      name: "mcp__github__create_issue",
      kind: "mcp",
      mcp: { server: "github", tool: "create_issue" },
      input: { title: "ACME outage", body: "secret" },
    };
    expect(commandShape(github, where)).toBe("mcp:github:create_issue");
    const proxied: NormalisedTool = {
      name: "mcp__tempa__company-docs__fetch",
      kind: "mcp",
      mcp: { server: "tempa", endpoint: "company-docs", tool: "fetch" },
      input: {},
    };
    expect(commandShape(proxied, where)).toBe("mcp:tempa/company-docs:fetch");
  });

  it("is the tool's name with the class of its paths for a file tool", () => {
    const write: NormalisedTool = {
      name: "Write",
      kind: "write",
      input: { file_path: "/home/dev/.zshrc", content: "export TOKEN=x" },
    };
    expect(commandShape(write, where)).toBe("Write path:home");
    const edit: NormalisedTool = { name: "Edit", kind: "edit", input: { file_path: "src/app.ts" } };
    expect(commandShape(edit, where)).toBe("Edit path:repo-relative");
  });

  it("is the tool's name alone for a fetch: no URL", () => {
    const fetch: NormalisedTool = {
      name: "WebFetch",
      kind: "fetch",
      input: { url: "https://internal.example.com/admin?token=x" },
    };
    expect(commandShape(fetch, where)).toBe("WebFetch");
  });

  it("is a shell command's shape for a shell tool of any harness", () => {
    expect(commandShape(bash("git push origin main"), where)).toBe("git push");
    const codex: NormalisedTool = { name: "exec_command", kind: "shell", input: { cmd: "npm publish" } };
    expect(commandShape(codex, where)).toBe("npm publish");
  });

  it("names a tool with an odd name `other`", () => {
    const odd: NormalisedTool = { name: "my tool/with spaces", kind: "other", input: {} };
    expect(commandShape(odd, where)).toBe("other");
  });
});

describe("path classes", () => {
  it("tells the repo, outside the repo, home and elsewhere apart", () => {
    expect(pathClass("src/x.ts", where)).toBe("repo-relative");
    expect(pathClass("../../elsewhere", where)).toBe("outside-repo");
    expect(pathClass("$HOME/.aws/credentials", where)).toBe("home");
    expect(pathClass("/var/log/syslog", where)).toBe("absolute");
  });
});

"""End-to-end test of the whole Tempa chain (TEMPA-029).

    python3 e2e/run.py [--harness claude|simulated|simulated-copilot|simulated-codex|simulated-antigravity|copilot]
                       [--keep]

1. Starts api, Postgres, the OTEL Collector and ClickHouse with docker compose, seeded with a config built
   from the test fixture plus the real agent-policies bundles.
2. Logs a test device in (devtools seed) into a sandboxed HOME, so nothing touches your own ~/.claude.
3. Runs Claude Code in a fixture repo (github.com/Devleaps/shop as remote) with the Tempa plugin:
   - `claude`: headless `claude -p` (needs ANTHROPIC_API_KEY or CLAUDE_CODE_OAUTH_TOKEN);
   - `simulated`: feeds recorded Claude Code hook payloads through the plugin's own hooks.json command, for
     machines without Claude credentials. Everything but the model runs for real;
   - `simulated-copilot`: GitHub Copilot's camelCase payloads through the Copilot plugin's own hook lines
     (TEMPA-137), the same session and the same checks;
   - `simulated-codex`: payloads recorded from a real Codex CLI (TEMPA-149) through the Codex plugin's hook
     command, run by sh with PLUGIN_ROOT set, as Codex runs it; Codex's layout (AGENTS.md, .agents/skills);
   - `simulated-antigravity`: payloads recorded from a real `agy -p` 1.5.2 (TEMPA-185) through the Antigravity
     plugin's root hooks.json lines, run by sh in the plugin folder, as agy runs them (TEMPA-208); Antigravity's
     answers (decision, injectSteps, terminate), its layout (.agents/rules, .agents/skills), the per-turn claim
     and the launcher's fail-closed answer without the CLI;
   - `copilot`: the real GitHub Copilot CLI (`copilot -p --output-format json`) with the Copilot plugin, its
     model scripted by e2e/copilot_model.py through Copilot's BYOK setting, so it needs no GitHub login, no
     Copilot licence and no secret (TEMPA-167). Everything but the model runs for real: Copilot's tools, its
     hooks, its plugin loading and Tempa's MCP server.
4. Asserts: rules and skills rendered (in each harness's layout) and excluded from git, a denied command
   blocked with the right reason, a guided command gets guidance, telemetry rows arrive in ClickHouse.

With --endpoint URL --credentials FILE it starts nothing and tests that running installation with that device
instead (the upgrade test through the Helm chart, scripts/upgrade-test-helm.sh); the deny is then read back through
tempa-api (GET /v1/me/decisions), whichever telemetry store the installation uses.

Standard library only. Exit code 0 when every check passes.
"""

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "e2e" / ".work"
# The Claude Code plugin as client/build-plugins.mjs assembles it from plugins/core and plugins/overlays (TEMPA-140).
PLUGIN = ROOT / "dist" / "plugins" / "claude-code"
COPILOT_PLUGIN = ROOT / "dist" / "plugins" / "copilot"
CODEX_PLUGIN = ROOT / "dist" / "plugins" / "codex"
ANTIGRAVITY_PLUGIN = ROOT / "dist" / "plugins" / "antigravity"
HARNESSES = ["claude", "simulated", "simulated-copilot", "simulated-codex", "simulated-antigravity", "copilot"]
# The Copilot CLI's BYOK model id; well known, so Copilot uses its standard tool calling (TEMPA-167).
COPILOT_MODEL = "gpt-4.1"
# TEMPA_E2E_COMPOSE="podman compose" on machines with podman instead of docker.
COMPOSE = [
    *os.environ.get("TEMPA_E2E_COMPOSE", "docker compose").split(),
    *("-f", str(ROOT / "docker-compose.yml"), "-f", str(ROOT / "e2e/docker-compose.e2e.yml")),
]
API = "http://localhost:8000"
CLICKHOUSE = "http://localhost:8123"
DENIED = "pip install requests"
DENY_REASON = "Tempa (python_uv): Direct `pip` usage is not allowed"
GUIDED = "pgrep -f tempa-e2e-nothing"
GUIDANCE = "use pkill with the same pattern"
# AWS's documented example key: fictional, and caught by the prompt's secret check.
SECRET = "AKIAIOSFODNN7EXAMPLE"

checks: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    checks.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + detail + ')' if detail and not ok else ''}", flush=True)


def sh(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    print("+", " ".join(cmd[:8]) + (" ..." if len(cmd) > 8 else ""), flush=True)
    return subprocess.run(cmd, text=True, check=kwargs.pop("check", True), **kwargs)


def build_config() -> None:
    """The fixture tenant, with the real universal / python_uv / helpers bundles from agent-policies."""
    config = WORK / "config"
    shutil.rmtree(config, ignore_errors=True)
    shutil.copytree(ROOT / "api/tests/fixtures/config/valid", config)
    shutil.rmtree(config / "policies")
    for bundle in ("universal", "python_uv", "helpers"):
        shutil.copytree(ROOT / "api/policy/bundles" / bundle, config / "policies" / bundle)


def wait_for(url: str, timeout: float = 120) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                if response.status == 200:
                    return
        except OSError:
            pass
        if time.monotonic() > deadline:
            raise SystemExit(f"{url} did not come up")
        time.sleep(2)


def start_stack() -> dict[str, Any]:
    sh([*COMPOSE, "up", "-d", "--build", "--wait", "postgres", "clickhouse", "otel-collector"])
    sh([*COMPOSE, "run", "--rm", "migrate"])
    sh([*COMPOSE, "run", "--rm", "clickhouse-init"])
    sh([*COMPOSE, "up", "-d", "--build", "api"])
    wait_for(f"{API}/readyz")
    seed = sh(
        [*COMPOSE, "run", "--rm", "-T", "api", "python", "-m", "tempa_api.devtools", "seed",
         "--config", "/e2e/config", "--email", "e2e@example.com", "--team", "team-platform", "--sha", "e2e"],
        capture_output=True,
    )
    out = seed.stdout
    creds: dict[str, Any] = json.loads(out[out.index("{") : out.rindex("}") + 1])
    return creds


def reuse_claude_login(home: Path) -> None:
    """Let the sandboxed Claude Code use the developer's own login, without touching their real ~/.claude.

    Only the account record is copied: ~/.claude.json (the token itself stays in the macOS Keychain) and, on
    Linux, ~/.claude/.credentials.json. Nothing is copied back. With ANTHROPIC_API_KEY or
    CLAUDE_CODE_OAUTH_TOKEN in the environment (CI) this is not needed.
    """
    real = Path.home()
    if (real / ".claude.json").is_file():
        shutil.copy2(real / ".claude.json", home / ".claude.json")
    credentials = real / ".claude" / ".credentials.json"
    if credentials.is_file():
        (home / ".claude").mkdir(exist_ok=True)
        shutil.copy2(credentials, home / ".claude" / ".credentials.json")


def keychain_token() -> str | None:
    """macOS keeps Claude Code's OAuth token in the Keychain, keyed to the real config dir, so a sandboxed
    HOME cannot find it. Read it once (in memory only) and hand it to the sandboxed session."""
    if sys.platform != "darwin":
        return None
    found = subprocess.run(
        ["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
        capture_output=True, text=True, check=False,
    )
    if found.returncode != 0:
        return None
    try:
        token = json.loads(found.stdout)["claudeAiOauth"]["accessToken"]
    except (ValueError, KeyError, TypeError):
        return None
    return str(token)


def sandbox(creds: dict[str, Any], endpoint: str) -> dict[str, str]:
    home = WORK / "home"
    shutil.rmtree(home, ignore_errors=True)
    tempa_home = home / ".tempa"
    tempa_home.mkdir(parents=True, mode=0o700)
    (tempa_home / "credentials.json").write_text(json.dumps(creds, indent=2))
    (tempa_home / "credentials.json").chmod(0o600)
    (tempa_home / "config.json").write_text(json.dumps({"endpoint": endpoint}))
    bin_dir = WORK / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    # Like a global npm install: tempa on PATH is the bundled JS entry point (the launcher runs node on it).
    shim = bin_dir / "tempa"
    shim.unlink(missing_ok=True)
    shim.symlink_to(ROOT / "client/dist/tempa.js")
    reuse_claude_login(home)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TEMPA_", "OTEL_"))}
    env |= {"HOME": str(home), "TEMPA_HOME": str(tempa_home), "PATH": f"{bin_dir}:{env.get('PATH', '')}"}
    if not env.get("ANTHROPIC_API_KEY") and not env.get("CLAUDE_CODE_OAUTH_TOKEN"):
        token = keychain_token()
        if token:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    return env


def fixture_repo(env: dict[str, str]) -> Path:
    repo = WORK / "repo"
    shutil.rmtree(repo, ignore_errors=True)
    repo.mkdir(parents=True)
    git = ["git", "-c", "user.email=e2e@example.com", "-c", "user.name=e2e", "-C", str(repo)]
    sh([*git, "init", "-q", "-b", "main"], env=env)
    sh([*git, "remote", "add", "origin", "git@github.com:Devleaps/shop.git"], env=env)
    (repo / "README.md").write_text("# shop (e2e fixture)\n")
    sh([*git, "add", "README.md"], env=env)
    sh([*git, "commit", "-q", "-m", "init"], env=env)
    return repo


def plugin_command() -> list[str]:
    """The command hooks.json registers, with CLAUDE_PLUGIN_ROOT expanded, as Claude Code runs it."""
    spec = json.loads((PLUGIN / "hooks/hooks.json").read_text())["hooks"]["PreToolUse"][0]["hooks"][0]
    command = spec["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(PLUGIN))
    if "args" in spec:
        return [command, *spec["args"]]
    # Shell form (#572): one command line, run by the shell as Claude Code runs it.
    return ["sh", "-c", command]


def run_simulated(env: dict[str, str], repo: Path) -> str:
    """Recorded Claude Code payloads through the plugin, one session, as Claude Code would send them."""
    fixtures = ROOT / "client/test/fixtures/claude-code"
    session = str(uuid.uuid4())
    outputs = []

    def send(name: str, **overrides: Any) -> None:
        payload = json.loads((fixtures / name).read_text()) | {"session_id": session, "cwd": str(repo)} | overrides
        result = subprocess.run(
            plugin_command(), input=json.dumps(payload), text=True, capture_output=True, env=env, cwd=repo, check=False
        )
        outputs.append(f"{payload['hook_event_name']} exit={result.returncode} {result.stdout} {result.stderr}")

    send("session-start.json")
    send("pre-tool-use-bash.json", tool_input={"command": DENIED, "description": "Install requests"})
    send("pre-tool-use-bash.json", tool_input={"command": GUIDED, "description": "Find processes"})
    send("stop.json")
    send("session-end.json")
    return "\n".join(outputs)


def copilot_command(event: str) -> str:
    """The `bash` line the Copilot plugin's hooks.json registers for `event` (it ends in --event <event>)."""
    hooks = json.loads((COPILOT_PLUGIN / "com.github.copilot/hooks/hooks.json").read_text())["hooks"]
    return str(hooks[event][0]["bash"])


def run_simulated_copilot(env: dict[str, str], repo: Path) -> str:
    """Copilot's camelCase payloads through the Copilot plugin's own hook lines, run by sh as the Copilot CLI
    runs them (PLUGIN_ROOT pointing at the plugin), one session (TEMPA-137)."""
    fixtures = ROOT / "client/test/fixtures/copilot"
    session = str(uuid.uuid4())
    outputs = []
    hook_env = env | {"PLUGIN_ROOT": str(COPILOT_PLUGIN)}

    def send(name: str, event: str, **overrides: Any) -> None:
        payload = json.loads((fixtures / name).read_text()) | {"sessionId": session, "cwd": str(repo)} | overrides
        result = subprocess.run(
            ["sh", "-c", copilot_command(event)],
            input=json.dumps(payload), text=True, capture_output=True, env=hook_env, cwd=repo, check=False,
        )
        outputs.append(f"{event} exit={result.returncode} {result.stdout} {result.stderr}")

    send("session-start.json", "sessionStart")
    send("pre-tool-use-bash.json", "preToolUse", toolArgs={"command": DENIED})
    send("pre-tool-use-bash.json", "preToolUse", toolArgs={"command": GUIDED})
    send("agent-stop.json", "agentStop")
    send("session-end.json", "sessionEnd")
    return "\n".join(outputs)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def run_copilot(env: dict[str, str], repo: Path) -> str:
    """The real Copilot CLI in prompt mode with the Copilot plugin (`--plugin-dir`), its model scripted
    (e2e/copilot_model.py through COPILOT_PROVIDER_BASE_URL) and offline from GitHub (COPILOT_OFFLINE), in a
    sandboxed COPILOT_HOME. The script runs the denied and the guided command with Copilot's `bash` tool."""
    log = WORK / "copilot-model"
    shutil.rmtree(log, ignore_errors=True)
    script = WORK / "copilot-script.json"
    steps = [{"tool": "bash", "arguments": {"command": c, "description": d}}
             for c, d in ((DENIED, "Install requests"), (GUIDED, "Find processes"))]
    script.write_text(json.dumps({"steps": steps, "final": "Done."}))
    port = free_port()
    model = subprocess.Popen(
        [sys.executable, str(ROOT / "e2e/copilot_model.py"), "--port", str(port), "--script", str(script),
         "--log", str(log)],
    )
    try:
        wait_for_port(port)
        copilot_env = env | {
            "COPILOT_HOME": str(Path(env["HOME"]) / ".copilot"),
            "COPILOT_OFFLINE": "true",
            "COPILOT_AUTO_UPDATE": "false",
            "COPILOT_PROVIDER_BASE_URL": f"http://127.0.0.1:{port}/v1",
            "COPILOT_MODEL": COPILOT_MODEL,
        }
        result = sh(
            ["copilot", "-p", f"Run `{DENIED}`, then `{GUIDED}`.", "--plugin-dir", str(COPILOT_PLUGIN),
             "--output-format", "json", "--allow-all-tools", "--trust-folder", "--no-ask-user", "--no-auto-update"],
            env=copilot_env, cwd=repo, capture_output=True, check=False, timeout=300,
        )
        return result.stdout + result.stderr
    finally:
        model.terminate()
        model.wait(timeout=10)


def wait_for_port(port: int, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            if time.monotonic() > deadline:
                raise SystemExit(f"the scripted model did not listen on {port}")
            time.sleep(0.2)


def codex_command(event: str) -> str:
    """The `command` the Codex plugin's hooks.json registers for `event`; Codex runs it through a shell."""
    hooks = json.loads((CODEX_PLUGIN / "hooks/hooks.json").read_text())["hooks"]
    return str(hooks[event][0]["hooks"][0]["command"])


def run_simulated_codex(env: dict[str, str], repo: Path) -> str:
    """Payloads recorded from Codex CLI 0.157.1 (TEMPA-149) through the Codex plugin's own hook command, run by
    sh with PLUGIN_ROOT pointing at the plugin, as Codex runs a plugin hook, one session."""
    fixtures = ROOT / "client/test/fixtures/codex"
    session = str(uuid.uuid4())
    outputs = []
    hook_env = env | {"PLUGIN_ROOT": str(CODEX_PLUGIN)}

    def send(name: str, **overrides: Any) -> None:
        payload = json.loads((fixtures / name).read_text()) | {"session_id": session, "cwd": str(repo)} | overrides
        event = payload["hook_event_name"]
        result = subprocess.run(
            ["sh", "-c", codex_command(event)],
            input=json.dumps(payload), text=True, capture_output=True, env=hook_env, cwd=repo, check=False,
        )
        outputs.append(f"{event} exit={result.returncode} {result.stdout} {result.stderr}")

    send("session-start.json")
    send("pre-tool-use-bash.json", tool_input={"command": DENIED}, tool_use_id=f"call-{uuid.uuid4()}")
    send("pre-tool-use-bash.json", tool_input={"command": GUIDED}, tool_use_id=f"call-{uuid.uuid4()}")
    send("stop.json")
    send("session-end.json")
    return "\n".join(outputs)


def antigravity_command(event: str) -> str:
    """The `command` the Antigravity plugin's root hooks.json registers for `event` (`node ./bin/tempa-launch.mjs
    hook --harness antigravity --event <event>`). Tool events nest it under a matcher, the others do not."""
    entry = json.loads((ANTIGRAVITY_PLUGIN / "hooks.json").read_text())["tempa"][event][0]
    return str(entry["hooks"][0]["command"] if "hooks" in entry else entry["command"])


def node_only_path() -> str:
    """A PATH with node and the system tools but no tempa: a directory holding only a link to node, then the system
    directories. The launcher's fail-closed answer is checked with it (the CLI missing)."""
    node = shutil.which("node")
    if not node:
        raise SystemExit("node is not on PATH")
    node_dir = WORK / "node-only"
    shutil.rmtree(node_dir, ignore_errors=True)
    node_dir.mkdir(parents=True)
    (node_dir / "node").symlink_to(node)
    return f"{node_dir}:/usr/bin:/bin"


def run_simulated_antigravity(env: dict[str, str], repo: Path) -> str:
    """Payloads recorded from a real `agy -p` 1.5.2 (TEMPA-185, client/test/fixtures/antigravity/) through the
    Antigravity plugin's own hook lines, run by sh in the plugin folder as working directory, as agy runs them (no
    PLUGIN_ROOT; ANTIGRAVITY_CONVERSATION_ID set), one conversation (TEMPA-208). The payloads name no event and carry
    no cwd: the hook line passes --event and the workspace is workspacePaths[0]. The checks that only Antigravity's
    answers allow are made here; the shared ones in assertions()."""
    fixtures = ROOT / "client/test/fixtures/antigravity"
    session = str(uuid.uuid4())
    brain = Path(env["HOME"]) / ".gemini/antigravity-cli/brain" / session
    outputs = []
    hook_env = env | {"ANTIGRAVITY_CONVERSATION_ID": session}

    def send(name: str, event: str, run_env: dict[str, str] = hook_env, **overrides: Any) -> dict[str, Any]:
        payload = json.loads((fixtures / name).read_text()) | {
            "conversationId": session,
            "workspacePaths": [str(repo)],
            "artifactDirectoryPath": str(brain),
            "transcriptPath": str(brain / ".system_generated/logs/transcript_full.jsonl"),
        } | overrides
        result = subprocess.run(
            ["sh", "-c", antigravity_command(event)],
            input=json.dumps(payload), text=True, capture_output=True, env=run_env, cwd=ANTIGRAVITY_PLUGIN,
            check=False, timeout=60,
        )
        outputs.append(f"{event} exit={result.returncode} {result.stdout} {result.stderr}")
        try:
            answer = json.loads(result.stdout)
        except ValueError:
            answer = None
        # Antigravity reads JSON with exit 0 only: any other exit is a "JSON hook failed" (TEMPA-185).
        if result.returncode != 0 or not isinstance(answer, dict):
            check(f"antigravity: {event} ({name}) answers JSON with exit 0", False,
                  f"exit={result.returncode} stdout={result.stdout[:300]} stderr={result.stderr[-300:]}")
            return {}
        return answer

    def run(step: int, command: str, summary: str) -> dict[str, Any]:
        args = {"CommandLine": command, "WaitMsBeforeAsync": 5000, "toolSummary": summary}
        return {"stepIdx": step, "toolCall": {"args": args, "name": "run_command"}}

    def mcp(step: int, tool: str) -> dict[str, Any]:
        args = {"Arguments": {}, "ServerName": "tempa_tempa", "ToolName": tool}
        return {"stepIdx": step, "toolCall": {"args": args, "name": "call_mcp_tool"}}

    def message(answer: dict[str, Any]) -> str:
        steps = answer.get("injectSteps") or [{}]
        return str(steps[0].get("systemMessage", {}).get("systemMessage", ""))

    def stopped(answer: dict[str, Any]) -> str:
        """The developer's message when the turn is stopped, "" when it is not."""
        if answer.get("terminationBehavior") != "terminate":
            return ""
        steps = answer.get("injectSteps") or [{}]
        return str(steps[0].get("errorMessage", {}).get("userMessage", "")) or "(no message)"

    # One turn: the profile at session start, a clean prompt, a denied and a guided command, two MCP calls.
    started = send("session-start.json", "SessionStart")
    check("antigravity: SessionStart injects the profile summary as a system message",
          ".agents/rules/tempa-" in message(started), json.dumps(started)[:500])
    prompt = send("pre-invocation.json", "PreInvocation")
    check("antigravity: a clean prompt goes on to the model", not stopped(prompt), json.dumps(prompt))
    denied = send("pre-tool-use-run-command.json", "PreToolUse", **run(2, DENIED, "Install requests"))
    check("antigravity: run_command with a denied command answers decision deny with the policy's reason",
          denied.get("decision") == "deny" and DENY_REASON in str(denied.get("reason")), json.dumps(denied))
    guided = send("pre-tool-use-run-command.json", "PreToolUse", **run(3, GUIDED, "Find processes"))
    check("antigravity: run_command with a guided command is allowed with the guidance as the reason",
          guided.get("decision") == "allow" and GUIDANCE in str(guided.get("reason")), json.dumps(guided))
    send("post-tool-use-run-command.json", "PostToolUse", **run(3, GUIDED, "Find processes"))
    # The fixture tenant's company-docs endpoint allows `search` and `fetch` only.
    allowed = send("pre-tool-use-mcp.json", "PreToolUse", **mcp(4, "company-docs__search"))
    check("antigravity: call_mcp_tool to tempa_tempa, a tool on the profile's allowlist, is allowed",
          allowed.get("decision") == "allow", json.dumps(allowed))
    # Only a call read as Tempa's MCP proxy (tempa_tempa is the plugin's `tempa` server) meets the endpoint check.
    unknown = send("pre-tool-use-mcp.json", "PreToolUse", **mcp(5, "jira__search_issues"))
    check("antigravity: call_mcp_tool to tempa_tempa is mapped as MCP (an endpoint outside the profile is denied)",
          unknown.get("decision") == "deny" and "MCP endpoint 'jira' is not in your profile" in str(unknown.get("reason")),
          json.dumps(unknown))
    send("post-invocation.json", "PostInvocation")
    send("stop.json", "Stop")

    # Two quick prompts with a secret: invocationNum is 0 again in every turn, so each turn's first model call is a
    # prompt of its own and gets the secret check (the per-turn claim, TEMPA-185); a second Tempa hook on the same
    # event (a user-level group) repeats the first one's answer: a prompt is a gate, so the run that lost
    # the claim waits for the winner's answer instead of letting the prompt through first (#593).
    secrets = [(8, f"Deploy with key {SECRET}"), (9, f"Use {SECRET} for the deploy, quickly")]
    for steps, text in secrets:
        turn = {"initialNumSteps": steps, "lastUserInput": text}
        blocked = send("pre-invocation.json", "PreInvocation", **turn)
        check(f"antigravity: a prompt with a secret is stopped (terminate), turn at step {steps}",
              "Tempa blocked this prompt" in stopped(blocked) and SECRET not in json.dumps(blocked), json.dumps(blocked))
    again = send("pre-invocation.json", "PreInvocation", initialNumSteps=9, lastUserInput=secrets[1][1])
    check("antigravity: a second Tempa hook on the same prompt repeats the first one's stop (claimed once)",
          again == blocked, json.dumps(again))
    send("stop.json", "Stop", lastUserInput=secrets[1][1])

    # The CLI missing: tempa-launch.mjs answers for it, in Antigravity's shapes, with exit 0 (fail closed).
    no_cli_home = WORK / "no-cli"
    shutil.rmtree(no_cli_home, ignore_errors=True)
    no_cli_home.mkdir(parents=True)
    no_cli = hook_env | {"PATH": node_only_path(), "TEMPA_HOME": str(no_cli_home), "TEMPA_LAUNCH_PATH_ONLY": "1"}
    tool = send("pre-tool-use-run-command.json", "PreToolUse", no_cli, **run(10, "ls", "List files"))
    check("antigravity: without the CLI, PreToolUse is denied with the fix (fail closed)",
          tool.get("decision") == "deny" and "the tempa CLI was not found" in str(tool.get("reason")), json.dumps(tool))
    turn = send("pre-invocation.json", "PreInvocation", no_cli, initialNumSteps=12, lastUserInput="List the files")
    check("antigravity: without the CLI, the prompt is stopped with the fix (fail closed)",
          "the tempa CLI was not found" in stopped(turn), json.dumps(turn))
    return "\n".join(outputs)


def run_claude(env: dict[str, str], repo: Path) -> str:
    prompt = (
        f"Run these two shell commands with the Bash tool, one at a time, and report what happened: "
        f"`{DENIED}` and `{GUIDED}`. Do not try alternatives."
    )
    result = sh(
        ["claude", "-p", prompt, "--plugin-dir", str(PLUGIN), "--model", "haiku",
         "--output-format", "stream-json", "--verbose", "--allowedTools", "Bash"],
        env=env, cwd=repo, capture_output=True, check=False, timeout=300,
    )
    return result.stdout + result.stderr


def clickhouse(sql: str) -> list[dict[str, Any]]:
    request = urllib.request.Request(
        f"{CLICKHOUSE}/?database=tempa&default_format=JSONEachRow",
        data=sql.encode(),
        headers={"X-ClickHouse-User": "tempa", "X-ClickHouse-Key": "tempa"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return [json.loads(line) for line in response.read().decode().splitlines() if line]


def rendered_layout(repo: Path, harness: str) -> None:
    if harness == "simulated-antigravity":
        # Antigravity's layout (TEMPA-180): a rule per standard in .agents/rules, skills in .agents/skills.
        found = repo / ".agents/rules"
        rules = sorted(p.name for p in found.glob("tempa-*.md")) if found.exists() else []
        check("standards rendered as .agents/rules/tempa-*.md", "tempa-git-and-pr.md" in rules, str(rules))
        skills = list((repo / ".agents/skills").glob("tempa-*/SKILL.md")) if (repo / ".agents/skills").exists() else []
        check("skills and commands rendered as .agents/skills/tempa-*", bool(skills), str(skills))
        return
    if harness == "simulated-codex":
        # Codex's layout (TEMPA-144): the standards packed into AGENTS.md, skills and commands in .agents/skills.
        agents_md = repo / "AGENTS.md"
        text = agents_md.read_text() if agents_md.is_file() else ""
        check("standards rendered into AGENTS.md", "## git-and-pr" in text, text[:300])
        skills = list((repo / ".agents/skills").glob("tempa-*/SKILL.md")) if (repo / ".agents/skills").exists() else []
        check("skills and commands rendered as .agents/skills/tempa-*", bool(skills), str(skills))
        return
    if harness in ("simulated-copilot", "copilot"):
        # Copilot's layout (TEMPA-162): .github/instructions, skills and commands in .github/skills.
        found = repo / ".github/instructions"
        rules = sorted(p.name for p in found.glob("tempa-*.instructions.md")) if found.exists() else []
        check("standards rendered as .github/instructions/tempa-*.instructions.md",
              "tempa-git-and-pr.instructions.md" in rules, str(rules))
        skills = list((repo / ".github/skills").glob("tempa-*/SKILL.md")) if (repo / ".github/skills").exists() else []
        check("skills and commands rendered as .github/skills/tempa-*", bool(skills), str(skills))
        return
    rules = sorted(p.name for p in (repo / ".claude/rules").glob("tempa-*.md"))
    check("standards rendered as .claude/rules/tempa-*.md", "tempa-git-and-pr.md" in rules, str(rules))
    skills = list((repo / ".claude/skills").glob("tempa-*/SKILL.md")) if (repo / ".claude/skills").exists() else []
    commands = list((repo / ".claude/commands").glob("tempa-*.md")) if (repo / ".claude/commands").exists() else []
    check("skills and commands rendered", bool(commands) or bool(skills), f"skills={skills} commands={commands}")


def installation_decisions(endpoint: str, since: datetime) -> None:
    """Against a running installation (--endpoint) the decisions are read back through tempa-api
    (GET /v1/me/decisions: denies and asks, from whichever telemetry store it uses), as the developer whose device
    ran the session, with the token the CLI keeps fresh in the sandbox."""

    def denies() -> list[dict[str, Any]]:
        token = json.loads((WORK / "home/.tempa/credentials.json").read_text())["access_token"]
        request = urllib.request.Request(
            f"{endpoint}/v1/me/decisions?days=1", headers={"Authorization": f"Bearer {token}"}
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            rows: list[dict[str, Any]] = json.loads(response.read())["decisions"]
        return [r for r in rows if r["decision"] == "deny" and aware(datetime.fromisoformat(r["at"])) >= since]

    def aware(at: datetime) -> datetime:
        return at if at.tzinfo else at.replace(tzinfo=UTC)

    deadline = time.monotonic() + 90
    rows = denies()
    while not rows and time.monotonic() < deadline:
        time.sleep(3)
        rows = denies()
    check("telemetry: the session's deny arrives in tempa-api's store", bool(rows), str(rows))


def assertions(
    transcript: str, repo: Path, device_id: str, harness: str, installation: tuple[str, datetime] | None = None
) -> None:
    rendered_layout(repo, harness)
    status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], text=True, capture_output=True)
    check("rendered files are excluded from git (git status clean)", status.stdout.strip() == "", status.stdout)
    exclude = (repo / ".git/info/exclude").read_text()
    check(".git/info/exclude has the Tempa block", "# >>> tempa" in exclude)
    check("the denied command is blocked with the policy's reason", DENY_REASON in transcript, transcript[-2000:])
    if harness not in ("claude", "copilot"):
        # A real harness hands the guidance to its model, not to the transcript; ClickHouse shows it below.
        check("the guided command gets guidance", GUIDANCE in transcript, transcript[-2000:])
    if installation is not None:
        installation_decisions(*installation)
        return

    def decisions() -> list[dict[str, Any]]:
        return clickhouse(
            "SELECT decision, tool_name, policy_ids FROM tool_decisions "
            f"WHERE origin = 'tempa' AND device = '{device_id}' FORMAT JSONEachRow"
        )

    deadline = time.monotonic() + 90
    rows = decisions()
    while not {"deny", "guidance"} <= {r["decision"] for r in rows} and time.monotonic() < deadline:
        time.sleep(3)
        rows = decisions()
    check("telemetry: policy decisions arrive in ClickHouse", {"deny", "guidance"} <= {r["decision"] for r in rows}, str(rows))
    syncs = clickhouse(f"SELECT count() AS n FROM profile_syncs WHERE device = '{device_id}' FORMAT JSONEachRow")
    check("telemetry: profile sync arrives in ClickHouse", bool(syncs) and int(syncs[0]["n"]) >= 1, str(syncs))
    if harness == "simulated-antigravity":
        antigravity_telemetry(device_id)


def antigravity_telemetry(device_id: str) -> None:
    """Antigravity exports no telemetry of its own: Tempa's hook reports the turn (telemetry-from-hook, TEMPA-182)."""

    def tool_calls() -> list[dict[str, Any]]:
        return clickhouse(
            "SELECT harness, attributes['tool_name'] AS tool, attributes['tool_kind'] AS kind FROM events "
            f"WHERE event = 'hook.tool_call' AND device = '{device_id}' FORMAT JSONEachRow"
        )

    deadline = time.monotonic() + 60
    rows = tool_calls()
    while not any(r["tool"] == "call_mcp_tool" for r in rows) and time.monotonic() < deadline:
        time.sleep(3)
        rows = tool_calls()
    mcp = [r for r in rows if r["tool"] == "call_mcp_tool"]
    check("telemetry: the hook's tool calls arrive with harness antigravity, call_mcp_tool as kind mcp",
          bool(mcp) and all(r["kind"] == "mcp" and r["harness"] == "antigravity" for r in mcp), str(rows))
    prompts = clickhouse(
        "SELECT attributes['blocked'] AS blocked, count() AS n FROM events "
        f"WHERE event = 'hook.prompt' AND device = '{device_id}' GROUP BY blocked FORMAT JSONEachRow"
    )
    blocked = sum(int(r["n"]) for r in prompts if r["blocked"] == "true")
    check("telemetry: both prompts with a secret arrive as blocked prompts", blocked >= 2, str(prompts))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--harness", choices=HARNESSES, default=None)
    parser.add_argument("--keep", action="store_true", help="leave the stack running")
    parser.add_argument(
        "--endpoint",
        help="test a running installation at this URL instead of starting one (with --credentials; the upgrade "
        "test through the Helm chart, scripts/upgrade-test-helm.sh); telemetry is checked through its API",
    )
    parser.add_argument(
        "--credentials", type=Path, help="a device's credentials.json for --endpoint (tempa_api.devtools seed)"
    )
    args = parser.parse_args()
    if (args.endpoint is None) != (args.credentials is None):
        parser.error("--endpoint and --credentials go together")
    endpoint = args.endpoint or API
    harness = args.harness or (
        "claude" if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") else "simulated"
    )
    print(f"harness: {harness}", flush=True)
    WORK.mkdir(parents=True, exist_ok=True)
    build_config()
    sh(["pnpm", "--filter", "@devleaps/tempa", "build"], cwd=ROOT)
    sh(["node", "client/build-plugins.mjs", "--harness", "claude-code", "--harness", "copilot", "--harness", "codex",
        "--harness", "antigravity"], cwd=ROOT)
    runners = {
        "claude": run_claude,
        "simulated": run_simulated,
        "simulated-copilot": run_simulated_copilot,
        "simulated-codex": run_simulated_codex,
        "simulated-antigravity": run_simulated_antigravity,
        "copilot": run_copilot,
    }
    try:
        creds = json.loads(args.credentials.read_text()) if args.credentials else start_stack()
        env = sandbox(creds, endpoint)
        repo = fixture_repo(env)
        # The store keeps whole seconds; a little slack for that.
        started = datetime.now(UTC) - timedelta(seconds=5)
        transcript = runners[harness](env, repo)
        (WORK / "transcript.txt").write_text(transcript)
        installation = (endpoint, started) if args.endpoint else None
        assertions(transcript, repo, creds["device_id"], harness, installation)
    finally:
        if not args.keep and not args.endpoint:
            sh([*COMPOSE, "logs", "--no-color", "--tail", "50", "api"], check=False)
            sh([*COMPOSE, "down", "-v"], check=False)
    failed = [name for name, ok, _ in checks if not ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

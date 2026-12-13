"""A scripted model for the GitHub Copilot CLI (TEMPA-167).

    python3 e2e/copilot_model.py --port 8765 --script script.json --log e2e/.work/copilot-model

with a script such as `{"steps": [{"tool": "bash", "arguments": {"command": "echo hi", "description": "Print hi"}}],
"final": "Done."}`; `e2e/run.py --harness copilot` writes its own.

An OpenAI-compatible chat completions endpoint for Copilot's BYOK mode (`COPILOT_PROVIDER_BASE_URL`). It answers
every agent turn with the next tool call of a fixed script and ends with a short text, so a real Copilot CLI runs
its real tools, hooks, plugins and MCP servers without a model, a GitHub login or a Copilot licence. Requests
without tools (session naming and other helpers) get a short text.

A script step names a tool exactly as the request's tool list does (`bash`, `view`), or a suffix after `*`
(`*company-docs__list_collections`) for an MCP tool whose prefix the harness chooses. The tool names each request
offered are written to `<log>/tools.json` (how TEMPA-167 learned Copilot's names), their schemas to
`tool-schemas.json` and the first turn's messages (system prompt, instructions, session start context) to
`first-request.json`.

Standard library only.
"""

import argparse
import json
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

MODEL = "gpt-4.1"


def tool_names(body: dict[str, Any]) -> list[str]:
    return [str(t.get("function", {}).get("name", "")) for t in body.get("tools") or []]


def done_steps(body: dict[str, Any]) -> int:
    """How many script steps this conversation has run: one per assistant message with tool calls."""
    return sum(1 for m in body.get("messages", []) if m.get("role") == "assistant" and m.get("tool_calls"))


def resolve(name: str, offered: list[str]) -> str | None:
    if not name.startswith("*"):
        return name if name in offered else None
    return next((t for t in offered if t.endswith(name[1:])), None)


class Script:
    def __init__(self, steps: list[dict[str, Any]], final: str, log: Path) -> None:
        self.steps = steps
        self.final = final
        self.log = log
        self.seen: dict[str, list[str]] = {}

    def answer(self, body: dict[str, Any]) -> dict[str, Any]:
        """The next message: a tool call (`tool_calls`) or the final text.

        Steps whose tool the harness did not offer (an MCP server a policy blocked) are left out, and noted in
        `<log>/skipped.txt`."""
        offered = tool_names(body)
        if not offered:
            return {"role": "assistant", "content": "ok"}
        self.seen[f"request-{len(self.seen) + 1}"] = offered
        (self.log / "tools.json").write_text(json.dumps(self.seen, indent=2))
        schemas = self.log / "tool-schemas.json"
        if not schemas.exists():
            schemas.write_text(json.dumps(body.get("tools"), indent=2))
        # The first agent turn's messages: the system prompt with the instructions, and the session start context.
        first = self.log / "first-request.json"
        if not first.exists():
            first.write_text(json.dumps(body.get("messages"), indent=2))
        runnable = []
        for spec in self.steps:
            name = resolve(str(spec["tool"]), offered)
            if name:
                runnable.append((name, spec.get("arguments", {})))
            else:
                with (self.log / "skipped.txt").open("a") as skipped:
                    skipped.write(f"{spec['tool']} not offered\n")
        step = done_steps(body)
        if step >= len(runnable):
            return {"role": "assistant", "content": self.final}
        name, arguments = runnable[step]
        call = {
            "id": f"call_{uuid.uuid4().hex[:12]}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)},
        }
        return {"role": "assistant", "content": None, "tool_calls": [call]}


def completion(message: dict[str, Any]) -> dict[str, Any]:
    finish = "tool_calls" if message.get("tool_calls") else "stop"
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": MODEL,
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
    }


def chunks(message: dict[str, Any]) -> list[dict[str, Any]]:
    """The same message as streamed chunks."""
    base = {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion.chunk",
            "created": int(time.time()), "model": MODEL}
    delta: dict[str, Any] = {"role": "assistant"}
    if message.get("tool_calls"):
        delta["tool_calls"] = [{"index": i, **c} for i, c in enumerate(message["tool_calls"])]
    else:
        delta["content"] = message.get("content") or ""
    finish = "tool_calls" if message.get("tool_calls") else "stop"
    return [
        {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
         "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}},
    ]


def handler(script: Script) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            with (script.log / "requests.log").open("a") as requests:
                requests.write(f"{self.command} {self.path}\n")

        def send_json(self, value: Any) -> None:
            data = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if self.path.rstrip("/").endswith("/models"):
                self.send_json({"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "tempa-e2e"}]})
                return
            self.send_error(404)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not self.path.rstrip("/").endswith("/chat/completions"):
                self.send_error(404)
                return
            message = script.answer(body)
            if not body.get("stream"):
                self.send_json(completion(message))
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            for chunk in chunks(message):
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--script", required=True, help="JSON: {steps: [{tool, arguments}], final: text}")
    parser.add_argument("--log", required=True, help="folder for tools.json and requests.log")
    args = parser.parse_args()
    spec = json.loads(Path(args.script).read_text())
    log = Path(args.log)
    log.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler(Script(spec["steps"], spec["final"], log)))
    server.serve_forever()


if __name__ == "__main__":
    main()

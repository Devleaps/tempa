"""The decision trail's secret redaction (#678, `tempa_api.redaction`). Pure: no database.

Every secret is built at run time from pieces, so no scanner takes the source for a leak.
"""

import json
import time

import pytest

from tempa_api.redaction import Counter, redact_jsonl, redact_text, redact_value, secret_file

SECRETS = {
    "github_token": "gh" + "p_" + "aB3dE5gH7j" * 4,
    "github_pat": "github" + "_pat_" + "11ABCDEFG0" * 3,
    "gitlab_token": "gl" + "pat-" + "abcdefghij" * 2,
    "anthropic_key": "sk-" + "ant-api03-" + "Zq9" * 10,
    "openai_key": "sk-" + "proj-" + "Q7w" * 12,
    "aws_access_key": "AK" + "IA" + "Z7Y6X5W4V3U2T1S0",
    "slack_token": "xo" + "xb-" + "1234567890-abcdefghij",
    "google_api_key": "AI" + "za" + "Sy" + "A1b2C3d4E5" * 3 + "f6g",
    "stripe_key": "sk" + "_live_" + "4eC39HqLyjWDarjtT1zdp7dc",
    "npm_token": "np" + "m_" + "a1B2c3D4e5" * 3 + "F6g7H8",
    "jwt": "ey"
    + "JhbGciOiJIUzI1NiJ9.ey"
    + "JzdWIiOiIxMjM0NTY3ODkwIn0."
    + "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV",
}


@pytest.mark.parametrize("kind", sorted(SECRETS))
def test_a_known_token_format_is_replaced(kind: str) -> None:
    counter = Counter()
    text = f"before {SECRETS[kind]} after"
    out = redact_text(text, counter)
    assert SECRETS[kind] not in out and out.startswith("before [REDACTED:") and out.endswith(" after")
    assert counter.total == 1


def test_private_keys_urls_and_headers() -> None:
    counter = Counter()
    key = "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n-----END OPENSSH PRIVATE KEY-----"
    text = (
        f"{key}\npostgres://app:Hunter2Hunter2@db.example.com/app\n"
        f"Authorization: Bearer {'abc.DEF-123_' * 3}\ncurl -H 'authorization: token {'z9' * 10}'"
    )
    out = redact_text(text, counter)
    assert "b3BlbnNzaC1rZXk" not in out and "Hunter2Hunter2" not in out and "abc.DEF" not in out
    assert "postgres://app:[REDACTED:url_credentials]@db.example.com/app" in out
    assert "z9z9" not in out
    # Redacting again changes nothing and counts nothing.
    again = Counter()
    assert redact_text(out, again) == out and again.total == 0


@pytest.mark.parametrize(
    "line",
    [
        "DB_PASSWORD=" + "s3cr3t-Value-99",
        'export API_KEY="' + "abcdef123456" + '"',
        "client_secret: " + "Zm9vYmFyYmF6cXV4",
        '"aws_secret_access_key": "' + "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY" + '"',
    ],
)
def test_an_assignment_to_a_secret_name_is_replaced(line: str) -> None:
    out = redact_text(line, Counter())
    assert "[REDACTED:" in out
    assert not any(part in out for part in ("s3cr3t", "abcdef123456", "Zm9vYmFy", "wJalrXUtn"))


@pytest.mark.parametrize(
    "line",
    [
        "PASSWORD=${DB_PASSWORD}",
        "api_key: <your-key>",
        "token = os.environ['TOKEN']",
        "password: changeme",
        "max_tokens = 4096",
        "the secret ingredient is love",
    ],
)
def test_stand_ins_and_prose_stay(line: str) -> None:
    counter = Counter()
    assert redact_text(line, counter) == line and counter.total == 0


def test_a_json_value_under_a_secret_key_goes_whole_and_escaped_strings_are_scanned() -> None:
    counter = Counter()
    value = {
        "input": {"token": "plain-but-secret-123", "command": "echo hi"},
        "usage": {"input_tokens": 1234},
        "text": 'config = {\\"password\\": \\"' + "Escaped-Secret-1" + '\\"}',
    }
    out = redact_value(value, counter)
    assert out["input"] == {"token": "[REDACTED:secret_field]", "command": "echo hi"}
    assert out["usage"] == {"input_tokens": 1234}
    assert "Escaped-Secret-1" not in out["text"]


@pytest.mark.parametrize(
    ("path", "secret"),
    [
        ("/repo/.env", True),
        ("/repo/.env.production", True),
        ("C:\\repo\\.env.local", True),
        ("/home/me/.ssh/id_ed25519", True),
        ("/repo/certs/server.pem", True),
        ("/home/me/.npmrc", True),
        ("/repo/.env.example", False),
        ("/repo/src/env.ts", False),
        ("/repo/README.md", False),
    ],
)
def test_secret_files(path: str, secret: bool) -> None:
    assert secret_file(path) is secret


def tool_round(use_id: str, name: str, tool_input: dict[str, object], output: str) -> list[str]:
    use = {"type": "tool_use", "id": use_id, "name": name, "input": tool_input}
    result = {"type": "tool_result", "tool_use_id": use_id, "content": output}
    return [
        json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [use]}}),
        json.dumps({"type": "user", "message": {"content": [result]}, "toolUseResult": {"stdout": output}}),
    ]


def test_a_secrets_file_read_or_written_is_withheld_whole() -> None:
    harmless = "FEATURE_FLAG=" + "blue-green-rollout"
    lines = [
        *tool_round("t1", "Read", {"file_path": "/repo/.env"}, harmless),
        *tool_round("t2", "Bash", {"command": "cat .env.local | head"}, harmless),
        *tool_round("t3", "Write", {"file_path": "/repo/.env", "content": harmless}, "written"),
        *tool_round("t4", "Read", {"file_path": "/repo/README.md"}, harmless),
    ]
    out = redact_jsonl("\n".join(lines) + "\n")
    records = [json.loads(line) for line in out.text.splitlines()]
    assert records[1]["message"]["content"][0]["content"] == "[REDACTED:secrets_file]"
    assert records[1]["toolUseResult"] == "[REDACTED:secrets_file]"
    assert records[3]["message"]["content"][0]["content"] == "[REDACTED:secrets_file]"
    assert records[4]["message"]["content"][0]["input"]["content"] == "[REDACTED:secrets_file]"
    assert records[7]["message"]["content"][0]["content"] == harmless  # README: kept
    assert out.entries == 8 and out.redactions == 7


def test_a_line_that_is_not_json_is_redacted_as_text_and_blank_lines_go() -> None:
    token = SECRETS["github_token"]
    out = redact_jsonl(f'{{"type":"user"}}\n\n{{"broken": "{token}\n')
    assert out.entries == 2 and token not in out.text and out.text.endswith("\n")


def test_tool_output_is_kept_in_full() -> None:
    big = "x" * 3_000_000
    out = redact_jsonl("\n".join(tool_round("t", "Bash", {"command": "yes"}, big)))
    assert json.loads(out.text.splitlines()[1])["toolUseResult"]["stdout"] == big


def _marked(records: list[object]) -> tuple[str, int]:
    out = redact_jsonl("\n".join(json.dumps(r) for r in records))
    return out.text, out.redactions


def test_codex_calls_on_a_secrets_file_are_withheld() -> None:
    call = {"type": "function_call", "name": "exec_command", "call_id": "c1"}
    patch = "*** Begin Patch\n*** Add File: .env\n+GREETING=plain-value-1\n*** End Patch"
    text, count = _marked(
        [
            {"type": "response_item", "payload": call | {"arguments": json.dumps({"cmd": "cat .env"})}},
            {
                "payload": {
                    "type": "function_call_output",
                    "call_id": "c1",
                    "output": "GREETING=plain-value-1",
                }
            },
            {"payload": {"type": "custom_tool_call", "name": "apply_patch", "call_id": "c2", "input": patch}},
            {"payload": {"type": "function_call_output", "call_id": "c3", "output": "kept as it is"}},
        ]
    )
    assert "plain-value-1" not in text
    assert "kept as it is" in text
    assert count == 2


def _patch_records() -> dict[str, dict[str, object]]:
    patch = "*** Begin Patch\n*** Update File: .env\n+GREETING=plain-value-1\n*** End Patch\n"
    shell = f"cd app && apply_patch <<EOF\n{patch}EOF"
    data = {"toolCallId": "p1", "toolName": "apply_patch"}
    call = {"type": "function_call", "name": "apply_patch", "call_id": "c1"}
    block = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": shell}}
    return {
        "copilot text": {"type": "tool.execution_start", "data": data | {"arguments": patch}},
        "copilot field": {"type": "tool.execution_start", "data": data | {"arguments": {"command": patch}}},
        "codex custom tool": {"payload": call | {"input": patch}},
        "codex arguments": {"payload": call | {"arguments": json.dumps({"input": patch})}},
        "codex command": {"payload": call | {"arguments": json.dumps({"command": patch})}},
        "codex argument list": {
            "payload": call | {"name": "shell", "arguments": json.dumps({"command": ["apply_patch", patch]})}
        },
        "codex heredoc": {
            "payload": call | {"name": "exec_command", "arguments": json.dumps({"cmd": shell})}
        },
        "codex command event": {
            "payload": {"type": "exec_command_begin", "call_id": "c1", "command": ["bash", "-lc", shell]}
        },
        "claude code": {"type": "assistant", "message": {"content": [block]}},
    }


@pytest.mark.parametrize("form", _patch_records())
def test_a_patch_of_a_secrets_file_is_withheld_in_every_form(form: str) -> None:
    record = _patch_records()[form]
    text, _ = _marked([record])
    assert "plain-value-1" not in text
    assert "[REDACTED:secrets_file]" in text
    other = json.loads(json.dumps(record).replace(".env", "a.txt"))
    assert "plain-value-1" in _marked([other])[0]


def test_copilot_calls_on_a_secrets_file_are_withheld() -> None:
    text, count = _marked(
        [
            {
                "type": "tool.execution_start",
                "data": {"toolCallId": "t1", "toolName": "view", "arguments": {"path": "/repo/.env"}},
            },
            {
                "type": "tool.execution_complete",
                "data": {"toolCallId": "t1", "result": {"content": "GREETING=plain-value-1"}},
            },
            {
                "type": "assistant.message",
                "data": {
                    "toolRequests": [
                        {
                            "toolCallId": "t2",
                            "name": "create",
                            "arguments": {"path": ".env", "file_text": "A=plain-value-1"},
                        }
                    ]
                },
            },
            {"type": "tool.execution_complete", "data": {"toolCallId": "t3", "result": {"content": "kept"}}},
        ]
    )
    assert "plain-value-1" not in text
    assert '"content":"kept"' in text
    assert count == 2


def test_a_line_separator_inside_a_string_does_not_split_the_record() -> None:
    line = json.dumps({"text": "one\u2028two\x85three"}, ensure_ascii=False)
    out = redact_jsonl(line + "\n")
    assert out.entries == 1
    assert json.loads(out.text) == {"text": "one\u2028two\x85three"}


@pytest.mark.parametrize("unit", ["-", "a-", "abcdefgh_"])
def test_a_long_run_without_a_secret_is_scanned_quickly(unit: str) -> None:
    text = unit * (1_000_000 // len(unit))
    started = time.monotonic()
    assert redact_text(text, Counter()) == text
    assert time.monotonic() - started < 10

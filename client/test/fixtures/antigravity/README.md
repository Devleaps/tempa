# Antigravity hook payloads: recorded

Recorded on 2026-11-06 (TEMPA-185) from a real `agy -p` 1.5.2 (language server 1.5.2, model
`gemini-3.8-flash-high`) on macOS, with a probe hook that wrote each hook's stdin to a file. The conversation id,
paths, prompt and command lines are replaced with fictional ones (`/Users/example`, `3b9f2c1e-...`); the keys, their
order and the value types are as recorded.

- The payload names no event: the file name says which `--event` the hook line passes. The CLI also sets
  `ANTIGRAVITY_CONVERSATION_ID` in the hook's environment; no `PLUGIN_ROOT`.
- Every event carries `artifactDirectoryPath`, `conversationId`, `lastUserInput` (the developer's prompt, at
  `SessionStart` too), `modelName`, `transcriptPath` and `workspacePaths`. Invocation events add `initialNumSteps`
  and `invocationNum` (from 0 in every turn); tool events `stepIdx` and `toolCall` (`args` an object); `PostToolUse`
  and `Stop` an `error` that is `""` on success; `Stop` `executionNum`, `fullyIdle` and `terminationReason`
  (`NO_TOOL_CALL` when the model answered).
- The tools `agy -p` gave Gemini 3.8 Flash are not the ones in the docs and in its own `stream-json` tool list
  (`view_file`, `write_to_file`, ...): it called `read_file` (`Path`), `write_file` (`Content`, `Path`), `edit_file`
  (`Path`, `Target`, `Replacement`), `run_command` (`CommandLine`, `WaitMsBeforeAsync`, `toolSummary`; no `Cwd`),
  `invoke_subagent` (`Prompt`, `Role`, `TypeName`) and, for every MCP tool, `call_mcp_tool` (`ServerName`
  `tempa_tempa`, `ToolName` `company-docs__list_collections`, `Arguments`).

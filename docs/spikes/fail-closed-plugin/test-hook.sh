#!/bin/sh
# Offline check of spike-hook.sh without Claude Code: feeds sample payloads on
# stdin and prints the output and exit status for each PreToolUse mode.
# Run from the repo root: sh docs/spikes/fail-closed-plugin/test-hook.sh
here=$(dirname "$0")
hook="$here/hooks/spike-hook.sh"
pre='{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"echo hi"}}'
for mode in allow deny crash crash-trapped badjson badschema; do
  out=$(printf '%s' "$pre" | TEMPA_SPIKE_MODE=$mode sh "$hook" 2>&1)
  rc=$?
  printf '%-14s exit=%s  %s\n' "$mode" "$rc" "$out"
done
start='{"hook_event_name":"SessionStart","source":"startup"}'
printf '%s' "$start" | sh "$hook"
for n in 300 10000 12000; do
  len=$(printf '%s' "$start" | TEMPA_SPIKE_CONTEXT_CHARS=$n sh "$hook" | sed 's/.*"additionalContext":"\(.*\)"}}/\1/' | tr -d '\n' | wc -c | tr -d ' ')
  printf 'SessionStart additionalContext requested=%s emitted=%s chars\n' "$n" "$len"
done

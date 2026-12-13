#!/bin/sh
# TEMPA-004 spike hook. One script for every event; it reads the hook JSON on
# stdin, optionally records it, and answers per event.
#
# Environment knobs (all optional):
#   TEMPA_SPIKE_RECORD_DIR   write each stdin payload to <dir>/<Event>.json
#   TEMPA_SPIKE_MODE         PreToolUse behaviour:
#                              allow          JSON allow (default)
#                              deny           JSON deny with a reason
#                              crash          exit 1, no trap: relies on onFailure "block"
#                              crash-trapped  a command fails under the fail-closed trap: exit 2
#                              hang           sleep past the hook timeout
#                              badjson        print invalid JSON and exit 0
#                              badschema      valid JSON, unknown permissionDecision
#   TEMPA_SPIKE_CONTEXT_CHARS  SessionStart: size of additionalContext to emit
#                              (default: a short one-line context)
#
# Fail-closed pattern: the EXIT trap turns any unexpected exit status other
# than 0 or 2 into exit 2 with a message on stderr, so the script blocks even
# where onFailure is not available (older Claude Code, events without it).

# shellcheck disable=SC2329 # invoked through `trap fail_closed EXIT`
fail_closed() {
  rc=$?
  if [ "$rc" -ne 0 ] && [ "$rc" -ne 2 ]; then
    echo "tempa: guard failed (exit $rc); blocking (fail closed)" >&2
    exit 2
  fi
}

set -eu
input=$(cat)
event=$(printf '%s' "$input" | sed -n 's/.*"hook_event_name" *: *"\([A-Za-z]*\)".*/\1/p' | head -n 1)
event=${event:-Unknown}

if [ -n "${TEMPA_SPIKE_RECORD_DIR:-}" ]; then
  mkdir -p "$TEMPA_SPIKE_RECORD_DIR"
  printf '%s\n' "$input" > "$TEMPA_SPIKE_RECORD_DIR/$event.json"
fi

session_context() {
  n=${TEMPA_SPIKE_CONTEXT_CHARS:-0}
  if [ "$n" -le 0 ]; then
    printf 'Tempa spike plugin active. Profile: spike. Ask the user before running rm.'
    return
  fi
  # Build exactly n characters: a START marker, then blocks of 100 characters
  # that each carry their offset (so a truncated preview shows where it was
  # cut), then an END marker.
  out="TEMPA-CONTEXT-START;"
  while [ ${#out} -lt $((n - 18)) ]; do
    block="[offset $(printf '%06d' ${#out})]"
    while [ ${#block} -lt 100 ]; do block="$block."; done
    out="$out$block"
  done
  out=$(printf '%s' "$out" | cut -c1-$((n - 18)))
  printf '%sTEMPA-CONTEXT-END;' "$out"
}

case "$event" in
  SessionStart)
    ctx=$(session_context)
    printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"%s"}}\n' "$ctx"
    ;;

  PreToolUse)
    mode=${TEMPA_SPIKE_MODE:-allow}
    case "$mode" in
      crash)
        echo "tempa: simulated crash" >&2
        exit 1
        ;;
      crash-trapped)
        trap fail_closed EXIT
        false # any failing command; set -e exits with 1, the trap makes it 2
        ;;
      hang)
        sleep 30
        ;;
      badjson)
        printf '{"hookSpecificOutput": not json\n'
        ;;
      badschema)
        printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"maybe"}}'
        ;;
      deny)
        printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"Tempa policy spike-deny: Bash is blocked in this spike run"}}'
        ;;
      *)
        printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"allow","permissionDecisionReason":"Tempa policy spike-allow","additionalContext":"Tempa: command allowed by the spike policy."}}'
        ;;
    esac
    ;;

  *)
    # UserPromptSubmit, PostToolUse, Stop, SessionEnd: record only.
    :
    ;;
esac
exit 0

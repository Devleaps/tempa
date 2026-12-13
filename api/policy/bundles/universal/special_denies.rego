package universal

# Special deny rules for security patterns

# Deny commands starting with absolute paths
# METADATA
# title: Executable by absolute path
# description: Denies any command that starts with an absolute path (/usr/bin/x), which would bypass the rules for the command's name.
# custom:
#   decision: deny
decisions contains decision if {
	startswith(input.parsed.original, "/")
	decision := {
		"action": "deny",
		"reason": "Absolute path executables are not allowed. Use command names directly (e.g., `pytest`) or relative paths (e.g., `./scripts/run.sh`).",
	}
}

# Deny commands starting with .venv/bin/
# METADATA
# title: Executable from .venv/bin/
# description: Denies running a tool straight from .venv/bin/; uv run runs it instead.
# custom:
#   decision: deny
decisions contains decision if {
	startswith(input.parsed.original, ".venv/bin/")
	decision := {
		"action": "deny",
		"reason": "Direct execution from `.venv/bin/` is not allowed. Use `uv run` to execute tools (e.g., `uv run pytest`).",
	}
}

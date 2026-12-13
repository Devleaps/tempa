package python_uv

# METADATA
# title: pip
# description: Python packages are managed with uv, not pip.
# custom:
#   decision: deny
decisions[decision] if {
	input.parsed.executable == "pip"
	decision := {"action": "deny", "reason": "Use uv instead of pip"}
}

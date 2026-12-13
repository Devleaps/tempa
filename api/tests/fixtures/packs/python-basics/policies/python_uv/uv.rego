package python_uv

decisions[decision] if {
	input.parsed.executable == "pip"
	decision := {"action": "deny", "reason": "Use uv instead of pip"}
}

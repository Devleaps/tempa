package web_guard

decisions[decision] if {
	input.parsed.executable == "npm"
	decision := {"action": "deny", "reason": "Use pnpm instead of npm"}
}

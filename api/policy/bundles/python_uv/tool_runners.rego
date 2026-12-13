package python_uv

# Tool runner policies - force usage via uv run

# Deny direct black usage
# METADATA
# title: black outside uv run
# description: Denies running black directly; the project's own version runs through uv run.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "black"
	decision := {
		"action": "deny",
		"reason": "Black must be run via uv. Use: uv run black .",
	}
}

# Deny direct ruff usage
# METADATA
# title: ruff outside uv run
# description: Denies running ruff directly; the project's own version runs through uv run.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "ruff"
	decision := {
		"action": "deny",
		"reason": "Ruff must be run via uv. Use: uv run ruff check . OR uv run ruff format .",
	}
}

# Deny direct mypy usage
# METADATA
# title: mypy outside uv run
# description: Denies running mypy directly; the project's own version runs through uv run.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "mypy"
	decision := {
		"action": "deny",
		"reason": "Mypy must be run via uv. Use: uv run mypy .",
	}
}

# Deny direct pytest usage
# METADATA
# title: pytest outside uv run
# description: Denies running pytest directly; the project's own version runs through uv run.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "pytest"
	decision := {
		"action": "deny",
		"reason": "Pytest must be run via uv. Use: uv run pytest",
	}
}

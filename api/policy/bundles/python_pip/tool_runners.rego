package python_pip

# Python tool runners - allow direct usage (not via uv)

# black - allow direct usage
# METADATA
# title: black
# description: "Allows black: direct usage."
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "black"
	decision := {"action": "allow"}
}

# mypy - allow direct usage
# METADATA
# title: mypy
# description: "Allows mypy: direct usage."
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "mypy"
	decision := {"action": "allow"}
}

# ruff check - allow
# METADATA
# title: ruff check
# description: Allows ruff check.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "ruff"
	input.parsed.subcommand == "check"
	decision := {"action": "allow"}
}

# ruff format - allow
# METADATA
# title: ruff format
# description: Allows ruff format.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "ruff"
	input.parsed.subcommand == "format"
	decision := {"action": "allow"}
}

# pytest - allow direct usage
# METADATA
# title: pytest
# description: "Allows pytest: direct usage."
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "pytest"
	decision := {"action": "allow"}
}

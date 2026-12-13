package py_uv

# Python work goes through uv: no pip, poetry or hand-made virtualenvs, tools through uv run, and new
# dependencies only when they have been on PyPI for a year. Self-contained: imports nothing.

exe := name if {
	parts := split(input.parsed.executable, "/")
	name := parts[count(parts) - 1]
}

python if exe == "python"

python if regex.match(`^python3(\.[0-9]+)?$`, exe)

uv_run if {
	exe == "uv"
	input.parsed.subcommand == "run"
}

uv_run_target := input.parsed.arguments[0] if uv_run

# --- other package managers ---------------------------------------------------------------------------------

decisions contains decision if {
	exe in {"pip", "pip3", "pipenv", "poetry", "virtualenv"}
	decision := {
		"action": "deny",
		"reason": "This project uses uv. Add a dependency with `uv add <package>` (`uv add --dev` for tools), install the locked ones with `uv sync`.",
	}
}

decisions contains decision if {
	uv_run_target in {"pip", "pip3"}
	decision := {
		"action": "deny",
		"reason": "`uv run pip` bypasses the lock file. Use `uv add <package>` or `uv sync`.",
	}
}

decisions contains decision if {
	exe == "uv"
	input.parsed.subcommand == "pip"
	input.parsed.arguments[0] in {"install", "uninstall"}
	decision := {
		"action": "deny",
		"reason": "`uv pip install` bypasses the lock file. Use `uv add <package>`, or `uv sync` for the locked dependencies.",
	}
}

decisions contains decision if {
	python
	input.parsed.options["-m"] in {"pip", "venv", "virtualenv"}
	decision := {
		"action": "deny",
		"reason": "uv manages the environment and its packages. Use `uv sync` and `uv add <package>`.",
	}
}

# --- running Python -----------------------------------------------------------------------------------------

decisions contains decision if {
	python
	input.parsed.options["-m"]
	not input.parsed.options["-m"] in {"pip", "venv", "virtualenv"}
	decision := {
		"action": "deny",
		"reason": "Run Python through uv so the project's environment is used: `python -m pytest` becomes `uv run pytest`.",
	}
}

decisions contains decision if {
	python
	not input.parsed.options["-m"]
	count(input.parsed.arguments) > 0
	not startswith(input.parsed.arguments[0], "scripts/")
	decision := {
		"action": "deny",
		"reason": "Run Python through uv so the project's environment is used: `python app.py` becomes `uv run app.py`. Scripts for people to review go in scripts/.",
	}
}

decisions contains {"action": "allow"} if {
	python
	count(input.parsed.arguments) == 0
	count(input.parsed.options) == 0
	count(input.parsed.flags) == 1
	input.parsed.flags[0] in {"--version", "-V"}
}

decisions contains decision if {
	startswith(input.parsed.executable, ".venv/")
	decision := {
		"action": "deny",
		"reason": "Run tools from the virtualenv through uv: `.venv/bin/pytest` becomes `uv run pytest`.",
	}
}

decisions contains decision if {
	uv_run
	python_target
	input.parsed.options["-c"]
	decision := {
		"action": "deny",
		"reason": "`uv run python -c` runs code the guardrails cannot inspect. Put it in a script or a test.",
	}
}

decisions contains decision if {
	uv_run
	python_target
	input.parsed.options["-m"]
	decision := {
		"action": "deny",
		"reason": "`uv run python -m` is not needed: `uv run python -m pytest` becomes `uv run pytest`.",
	}
}

decisions contains decision if {
	uv_run
	python_target
	not input.parsed.options["-c"]
	not input.parsed.options["-m"]
	count(input.parsed.arguments) > 1
	decision := {
		"action": "deny",
		"reason": "`uv run python script.py` is not needed: run `uv run script.py`.",
	}
}

python_target if uv_run_target == "python"

python_target if regex.match(`^python3(\.[0-9]+)?$`, uv_run_target)

# A test file run directly misses pytest's discovery and fixtures
decisions contains decision if {
	endswith(uv_run_target, ".py")
	regex.match(`(^|/)(test_[^/]*|[^/]*_test)\.py$`, uv_run_target)
	decision := {
		"action": "deny",
		"reason": "Run tests with pytest: `uv run pytest tests/test_x.py`.",
	}
}

decisions contains decision if {
	exe in {"black", "mypy", "pytest", "ruff"}
	decision := {
		"action": "deny",
		"reason": concat("", ["Run ", exe, " through uv so the locked version is used: `uv run ", exe, "`."]),
	}
}

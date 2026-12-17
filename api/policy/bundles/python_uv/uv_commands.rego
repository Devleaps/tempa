package python_uv

import data.helpers

# UV package manager policies

# Direct pip usage denied
# METADATA
# title: pip
# description: Denies pip itself; dependencies are added with uv add and synced with uv sync.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "pip"
	decision := {
		"action": "deny",
		"reason": "Direct `pip` usage is not allowed. To add dependencies: use `uv add package-name` (has integrated whitelist). To sync existing dependencies: use `uv sync`. Example: `uv add requests`",
	}
}

# Deny uv run pip
# METADATA
# title: uv run pip
# description: Denies uv run pip.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "run"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "pip"
	decision := {
		"action": "deny",
		"reason": "Arbitrary `pip` installation not allowed via `uv run`. To add dependencies: use `uv add package-name` (has integrated whitelist). To sync existing dependencies: use `uv sync`. Example: `uv add requests`",
	}
}

# Deny uv pip install specifically
# METADATA
# title: uv pip install
# description: Denies uv pip install; uv add manages the dependency instead.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "pip"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "install"
	decision := {
		"action": "deny",
		"reason": "`uv pip install` is not allowed. Use `uv add` instead for better dependency management. Example: `uv add package-name`",
	}
}

# Helper to check if argument is python executable
is_python_executable(arg) if {
	arg == "python"
}

is_python_executable(arg) if {
	startswith(arg, "python3")
}

# Deny uv run python -c (arbitrary code execution)
# METADATA
# title: uv run python -c
# description: Denies running inline Python code through uv run python -c (arbitrary code execution).
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "run"
	count(input.parsed.arguments) > 0
	is_python_executable(input.parsed.arguments[0])
	input.parsed.options["-c"]
	decision := {
		"action": "deny",
		"reason": "Arbitrary code execution via `uv run python -c` is not allowed for security reasons. Place code in a script file or use the existing test framework instead.",
	}
}

# Deny uv run python -m (use uv run directly with tool name)
# METADATA
# title: uv run python -m
# description: Denies uv run python -m; uv run takes the tool's name directly.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "run"
	count(input.parsed.arguments) > 0
	is_python_executable(input.parsed.arguments[0])
	input.parsed.options["-m"]
	decision := {
		"action": "deny",
		"reason": "`uv run python -m` is redundant. Use `uv run` directly with the module. Example: `uv run python -m pytest` → `uv run pytest`",
	}
}

# Deny uv run python script.py (redundant)
# METADATA
# title: uv run python script.py
# description: Denies the redundant uv run python script.py; uv run runs the script directly.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "run"
	count(input.parsed.arguments) > 1
	is_python_executable(input.parsed.arguments[0])
	not input.parsed.options["-c"]
	not input.parsed.options["-m"]
	decision := {
		"action": "deny",
		"reason": "`uv run python` is redundant. Use `uv run` directly with the script. Example: `uv run python script.py` → `uv run script.py`",
	}
}

# Deny python -m venv
# METADATA
# title: python -m venv
# description: Denies python -m venv.
# custom:
#   decision: deny
decisions contains decision if {
	is_python_executable(input.parsed.executable)
	input.parsed.options["-m"] == "venv"
	decision := {
		"action": "deny",
		"reason": "Direct venv creation not allowed. UV manages environments automatically - use 'uv sync' instead.",
	}
}

# Deny python -m <module>
# METADATA
# title: "python -m <module>"
# description: Denies running a module with python -m (other than venv); uv run runs it instead.
# custom:
#   decision: deny
decisions contains decision if {
	is_python_executable(input.parsed.executable)
	input.parsed.options["-m"]
	input.parsed.options["-m"] != "venv"
	decision := {
		"action": "deny",
		"reason": "Direct python execution not allowed. Use `uv run` instead. Example: `python -m pytest` → `uv run pytest`",
	}
}

# Deny direct python execution (except scripts/ which falls through to ASK)
# METADATA
# title: python outside scripts/
# description: Denies running python directly, except a script under scripts/, which is left to the default decision (ask).
# custom:
#   decision: deny
decisions contains decision if {
	is_python_executable(input.parsed.executable)
	not input.parsed.options["-m"]
	not contains(input.event.command, "scripts/")
	decision := {
		"action": "deny",
		"reason": "Direct python execution not allowed. Use `uv run` instead. Example: `python script.py` → `uv run script.py` Or move scripts to `scripts/` folder for user review.",
	}
}

# Allowed uv add flags (don't affect package validation)
uv_add_safe_flags := ["--dev", "-d", "--optional", "--group"]

# Check if all flags are safe for uv add
uv_add_has_only_safe_flags if {
	count(input.parsed.flags) == 0
}

uv_add_has_only_safe_flags if {
	count(input.parsed.flags) > 0
	every flag in input.parsed.flags {
		flag in uv_add_safe_flags
	}
}

# Check PyPI package age for uv add
# METADATA
# title: uv add of a package younger than 365 days
# description: Denies uv add of a package whose first release on PyPI is less than 365 days old.
# custom:
#   decision: deny
#   reason: Package '<name>' is only <n> days old (first released <version>). Policy requires packages to be at least 365 days old for security and stability.
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "add"
	uv_add_has_only_safe_flags
	input.pypi_metadata.age_days < 365
	decision := {
		"action": "deny",
		"reason": sprintf("Package '%v' is only %v days old (first released %v). Policy requires packages to be at least 365 days old for security and stability.", [input.pypi_metadata.name, input.pypi_metadata.age_days, input.pypi_metadata.first_version]),
	}
}

# Allow uv add for packages >= 365 days old
# METADATA
# title: uv add of a package at least 365 days old
# description: Allows uv add (with only --dev, -d, --optional or --group) of a package whose first release on PyPI is at least 365 days old.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "add"
	uv_add_has_only_safe_flags
	input.pypi_metadata.age_days >= 365
	decision := {"action": "allow"}
}

# Deny uv add if PyPI metadata is missing (package not found)
# METADATA
# title: uv add of a package PyPI does not know
# description: Denies uv add of a package that is not on PyPI, so its age cannot be checked.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "add"
	uv_add_has_only_safe_flags
	not input.pypi_metadata
	decision := {
		"action": "deny",
		"reason": "Package not found on PyPI. Cannot verify package age for security policy.",
	}
}

# Deny uv add with unsafe flags
# METADATA
# title: uv add with unsafe flags
# description: Denies uv add with any flag other than --dev, -d, --optional or --group.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "add"
	not uv_add_has_only_safe_flags
	decision := {
		"action": "deny",
		"reason": "uv add: unsupported flags detected. Only --dev, -d, --optional, and --group flags are allowed.",
	}
}

# Deny uv run executing a test file directly (should use pytest)
# Only the executed file counts: tools such as pytest, black and ruff may take
# test files as arguments.
# METADATA
# title: uv run test_*.py
# description: Denies running a test file (test_*.py) directly with uv run; pytest runs tests.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "run"
	count(input.parsed.arguments) > 0
	arg := input.parsed.arguments[0]
	contains(arg, "test_")
	endswith(arg, ".py")
	decision := {
		"action": "deny",
		"reason": "Direct execution of test files is not allowed. Use `uv run pytest` to run tests with proper test discovery and fixtures. Example: `uv run pytest tests/`",
	}
}

# METADATA
# title: uv run *_test.py
# description: Denies running a test file (*_test.py) directly with uv run; pytest runs tests.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "run"
	count(input.parsed.arguments) > 0
	arg := input.parsed.arguments[0]
	contains(arg, "_test")
	endswith(arg, ".py")
	decision := {
		"action": "deny",
		"reason": "Direct execution of test files is not allowed. Use `uv run pytest` to run tests with proper test discovery and fixtures. Example: `uv run pytest tests/`",
	}
}

# Allow uv tool install
# METADATA
# title: uv tool install
# description: Allows uv tool install.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "tool"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "install"
	decision := {"action": "allow"}
}

# Allow uv sync
# METADATA
# title: uv sync
# description: Allows uv sync.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "sync"
	decision := {"action": "allow"}
}

# Allow uv remove
# METADATA
# title: uv remove
# description: Allows uv remove.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "remove"
	decision := {"action": "allow"}
}

# Whitelisted tools allowed
uv_run_allowed_tools := ["black", "ruff", "mypy", "pytest"]

# Deny uv run pytest with unsafe paths
# METADATA
# title: uv run pytest with unsafe paths
# description: Denies uv run pytest with a path that is not workspace-relative (absolute, ../ or /tmp).
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "run"
	count(input.parsed.arguments) > 1
	input.parsed.arguments[0] == "pytest"
	some arg in input.parsed.arguments
	not helpers.is_safe_path(arg)
	decision := {
		"action": "deny",
		"reason": "pytest with unsafe paths is not allowed. Use workspace-relative paths only (no absolute paths, no ../, no /tmp).",
	}
}

# Allow whitelisted uv run tools
# METADATA
# title: uv run black, ruff, mypy or pytest
# description: Allows uv run with one of the listed tools (black, ruff, mypy, pytest).
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "run"
	count(input.parsed.arguments) > 0
	some tool in uv_run_allowed_tools
	input.parsed.arguments[0] == tool
	decision := {"action": "allow"}
}

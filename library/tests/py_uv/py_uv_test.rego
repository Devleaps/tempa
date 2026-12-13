package py_uv_test

# Rego unit tests for the py_uv bundle of the python-fastapi pack. The input is what the policy engine's
# parser produces for one command; api/tests/test_library_policies.py runs real command lines through the
# engine.

import data.py_uv

command(executable, subcommand, arguments, flags, options) := {"parsed": {
	"executable": executable,
	"subcommand": subcommand,
	"arguments": arguments,
	"flags": flags,
	"options": options,
	"repeated_options": {},
	"redirects": [],
}}

actions(decisions) := {d.action | some d in decisions}

test_pip_is_denied if {
	decisions := py_uv.decisions with input as command("pip", "install", ["requests"], [], {})
	actions(decisions) == {"deny"}
}

test_uv_pip_install_is_denied if {
	decisions := py_uv.decisions with input as command("uv", "pip", ["install", "requests"], [], {})
	actions(decisions) == {"deny"}
}

test_bare_python_is_denied if {
	decisions := py_uv.decisions with input as command("python3", null, ["app.py"], [], {})
	actions(decisions) == {"deny"}
}

test_python_version_is_allowed if {
	decisions := py_uv.decisions with input as command("python3", null, [], ["--version"], {})
	actions(decisions) == {"allow"}
}

test_python_m_pytest_is_denied if {
	decisions := py_uv.decisions with input as command("python", null, [], [], {"-m": "pytest"})
	actions(decisions) == {"deny"}
}

test_uv_run_pytest_is_allowed if {
	decisions := py_uv.decisions with input as command("uv", "run", ["pytest", "tests"], ["-q"], {})
	actions(decisions) == {"allow"}
}

test_uv_run_pytest_outside_the_workspace_is_denied if {
	decisions := py_uv.decisions with input as command("uv", "run", ["pytest", "/etc"], [], {})
	actions(decisions) == {"deny"}
}

test_bare_ruff_is_denied if {
	decisions := py_uv.decisions with input as command("ruff", "check", ["."], [], {})
	actions(decisions) == {"deny"}
}

test_uv_run_test_file_is_denied if {
	decisions := py_uv.decisions with input as command("uv", "run", ["tests/test_api.py"], [], {})
	actions(decisions) == {"deny"}
}

test_uv_sync_is_allowed if {
	decisions := py_uv.decisions with input as command("uv", "sync", [], ["--all-packages"], {})
	actions(decisions) == {"allow"}
}

test_alembic_revision_is_allowed if {
	decisions := py_uv.decisions with input as command("uv", "run", ["alembic", "revision"], ["--autogenerate"], {"-m": "x"})
	actions(decisions) == {"allow"}
}

test_alembic_upgrade_is_left_to_the_default if {
	decisions := py_uv.decisions with input as command("uv", "run", ["alembic", "upgrade", "head"], [], {})
	actions(decisions) == set()
}

test_established_package_is_allowed if {
	inp := object.union(command("uv", "add", ["httpx"], [], {}), {"pypi_metadata": {"name": "httpx", "age_days": 2000}})
	decisions := py_uv.decisions with input as inp
	actions(decisions) == {"allow"}
}

test_young_package_is_denied if {
	inp := object.union(command("uv", "add", ["shiny"], [], {}), {"pypi_metadata": {"name": "shiny", "age_days": 30}})
	decisions := py_uv.decisions with input as inp
	actions(decisions) == {"deny"}
}

test_unknown_package_is_denied if {
	decisions := py_uv.decisions with input as command("uv", "add", ["no-such-package"], [], {})
	actions(decisions) == {"deny"}
}

test_uv_add_from_git_is_denied if {
	decisions := py_uv.decisions with input as command("uv", "add", [], [], {"--git": "https://example.com/x.git"})
	actions(decisions) == {"deny"}
}

test_pyproject_edit_activates_the_uv_guidance if {
	activations := py_uv.guidance_activations with input as {"file_path": "pyproject.toml"}
	activations == {"uv_pyproject"}
}

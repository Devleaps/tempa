package py_uv

# What uv may do without asking: sync the locked environment, manage dependencies (with the age check), run
# the project's tools and read-only Alembic commands.

decisions contains {"action": "allow"} if {
	exe == "uv"
	input.parsed.subcommand in {"lock", "remove", "sync", "tree", "version"}
}

# --- uv add: only packages that have been on PyPI for a year ------------------------------------------------

# The engine adds input.pypi_metadata for uv add (the package's first release); local evaluation leaves it
# to the server.
uv_add_flags := {"--dev", "-d", "--group", "--optional"}

uv_add if {
	exe == "uv"
	input.parsed.subcommand == "add"
}

uv_add_plain if {
	uv_add
	every name in input.parsed.flags {
		name in uv_add_flags
	}
	every name, _ in input.parsed.options {
		name in uv_add_flags
	}
}

decisions contains {"action": "allow"} if {
	uv_add_plain
	input.pypi_metadata.age_days >= 365
}

decisions contains decision if {
	uv_add_plain
	input.pypi_metadata.age_days < 365
	decision := {
		"action": "deny",
		"reason": concat("", [
			"Package '", input.pypi_metadata.name,
			"' has been on PyPI for less than a year. New dependencies must have been released for at least 365 days; pick an established package or ask a person.",
		]),
	}
}

decisions contains decision if {
	uv_add_plain
	not input.pypi_metadata
	decision := {
		"action": "deny",
		"reason": "The package was not found on PyPI, so its age cannot be checked. Check the name.",
	}
}

decisions contains decision if {
	uv_add
	not uv_add_plain
	decision := {
		"action": "deny",
		"reason": "uv add takes only --dev, --group and --optional here: a git URL, path or index skips the package checks.",
	}
}

# --- uv run -------------------------------------------------------------------------------------------------

uv_run_tools := {"black", "mypy", "pytest", "ruff"}

alembic_reads := {"check", "current", "heads", "history", "revision", "show"}

decisions contains {"action": "allow"} if {
	uv_run_target in uv_run_tools
	all_paths_safe
}

decisions contains {"action": "allow"} if {
	uv_run_target == "alembic"
	input.parsed.arguments[1] in alembic_reads
}

decisions contains decision if {
	uv_run_target in uv_run_tools
	not all_paths_safe
	decision := {
		"action": "deny",
		"reason": "Use workspace-relative paths with the project's tools (no absolute paths, no ../, no shell variables).",
	}
}

all_paths_safe if {
	every word in input.parsed.arguments {
		safe_path(word)
	}
	every _, word in input.parsed.options {
		safe_path(word)
	}
}

safe_path(word) if {
	not input.expanded_words[word]
	path := trim(resolved(word), "\"'")
	not startswith(path, "/")
	not startswith(path, "~")
	path != ".."
	not startswith(path, "../")
	not contains(path, "/../")
	not endswith(path, "/..")
}

resolved(word) := path if path := input.resolved_paths[word]

resolved(word) := word if not input.resolved_paths[word]

# --- file edits ---------------------------------------------------------------------------------------------

# After an edit of pyproject.toml the engine reminds the agent to change dependencies with uv add
guidance_activations contains "uv_pyproject" if endswith(input.file_path, "pyproject.toml")

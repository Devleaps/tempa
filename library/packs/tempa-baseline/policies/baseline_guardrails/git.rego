package baseline_guardrails

# git: reading and everyday branch work are allowed; what throws work away or rewrites shared history is asked
# about; force pushes are denied.

git_command := input.parsed.subcommand if exe == "git"

git_args := input.parsed.arguments if exe == "git"

git_reads := {
	"blame", "describe", "diff", "grep", "log", "ls-files", "ls-remote", "ls-tree", "merge-base", "rev-list",
	"rev-parse", "shortlog", "show", "status",
}

git_everyday := {"fetch", "init", "merge", "pull", "switch"}

decisions contains {"action": "allow"} if git_command in git_reads

decisions contains {"action": "allow"} if git_command in git_everyday

decisions contains {"action": "allow"} if {
	exe == "git"
	"--version" in switches
}

# git add with workspace paths (secret files are denied in secrets.rego)
decisions contains {"action": "allow"} if {
	git_command == "add"
	all_paths_safe
}

decisions contains {"action": "allow"} if {
	git_command == "mv"
	all_paths_safe
}

commit_message if {
	some name in {"-m", "--message", "-F", "--file", "--amend", "-C", "--reuse-message"}
	name in switches
}

decisions contains {"action": "allow"} if {
	git_command == "commit"
	commit_message
	not skips_hooks
}

skips_hooks if {
	exe == "git"
	"--no-verify" in switches
}

skips_hooks if {
	git_command == "commit"
	"-n" in switches
}

decisions contains decision if {
	skips_hooks
	decision := {
		"action": "ask",
		"reason": "--no-verify skips the repository's hooks, which often scan for secrets and run checks. Fix what the hook reports, or confirm it.",
	}
}

# --- branches and the working tree --------------------------------------------------------------------------

branch_force_delete if {
	git_command == "branch"
	"-D" in switches
}

branch_force_delete if {
	git_command == "branch"
	some delete in {"-d", "--delete"}
	delete in switches
	some force in {"-f", "--force"}
	force in switches
}

decisions contains {"action": "allow"} if {
	git_command == "branch"
	not branch_force_delete
}

decisions contains decision if {
	branch_force_delete
	decision := {
		"action": "ask",
		"reason": "git branch -D deletes a branch even when its commits are merged nowhere. Confirm it, or use git branch -d.",
	}
}

# git checkout -- <path>, git checkout . and git checkout -f throw away uncommitted changes
checkout_discards if {
	git_command == "checkout"
	some name in {"--", "-f", "--force"}
	name in switches
}

checkout_discards if {
	git_command == "checkout"
	some argument in git_args
	argument in {".", "*"}
}

decisions contains {"action": "allow"} if {
	git_command == "checkout"
	not checkout_discards
}

restore_discards if {
	git_command == "restore"
	not "--staged" in switches
}

restore_discards if {
	git_command == "restore"
	some name in {"--worktree", "-W"}
	name in switches
}

decisions contains {"action": "allow"} if {
	git_command == "restore"
	not restore_discards
}

reset_discards if {
	git_command == "reset"
	"--hard" in switches
}

decisions contains {"action": "allow"} if {
	git_command == "reset"
	not reset_discards
}

stash_discards if {
	git_command == "stash"
	git_args[0] in {"clear", "drop"}
}

decisions contains {"action": "allow"} if {
	git_command == "stash"
	not stash_discards
}

clean_deletes if {
	git_command == "clean"
	some name in switches
	regex.match(`^(-[A-Za-z]*f|--force)`, name)
}

decisions contains decision if {
	discards_work
	decision := {
		"action": "ask",
		"reason": "This git command throws away uncommitted changes or stashed work for good. Confirm it, or commit or stash first.",
	}
}

discards_work if checkout_discards

discards_work if restore_discards

discards_work if reset_discards

discards_work if stash_discards

discards_work if clean_deletes

rewrites_history if git_command in {"filter-branch", "filter-repo", "replace"}

rewrites_history if {
	git_command == "reflog"
	git_args[0] in {"delete", "expire"}
}

rewrites_history if {
	git_command == "update-ref"
	"-d" in switches
}

rewrites_history if {
	git_command == "gc"
	some name in switches
	startswith(name, "--prune")
}

decisions contains decision if {
	rewrites_history
	decision := {
		"action": "ask",
		"reason": "This git command rewrites or prunes history, which cannot be undone. Confirm it.",
	}
}

decisions contains {"action": "allow"} if {
	git_command == "reflog"
	not rewrites_history
}

decisions contains {"action": "allow"} if {
	git_command == "rebase"
	some name in {"--abort", "--continue", "--quit", "--skip"}
	name in switches
}

decisions contains {"action": "allow"} if {
	git_command in {"remote", "tag", "worktree"}
	count(git_args) == 0
}

decisions contains {"action": "allow"} if {
	git_command in {"remote", "worktree"}
	git_args[0] in {"get-url", "list", "show"}
}

decisions contains {"action": "allow"} if {
	git_command == "config"
	some name in {"--get", "--get-all", "--list", "-l"}
	name in switches
}

# git -c name=value can set an alias or a hook command that runs anything (git switch -c <branch> and
# git commit -c <commit> take no name=value)
git_config_override if {
	exe == "git"
	contains(input.parsed.options["-c"], "=")
}

git_config_override if {
	exe == "git"
	some value in input.parsed.repeated_options["-c"]
	contains(value, "=")
}

decisions contains decision if {
	git_config_override
	decision := {
		"action": "ask",
		"reason": "git -c can set configuration that runs commands (aliases, hooks, ssh). Confirm it.",
	}
}

git_locations contains path if {
	exe == "git"
	some name in {"-C", "--git-dir", "--work-tree"}
	path := input.parsed.options[name]
}

# git applies every -C in turn, so earlier ones count too
git_locations contains path if {
	exe == "git"
	some path in input.parsed.repeated_options["-C"]
}

decisions contains decision if {
	some path in git_locations
	not safe_path(path)
	decision := {
		"action": "ask",
		"reason": "This git command works on a repository outside the workspace. Confirm it.",
	}
}

# --- push ---------------------------------------------------------------------------------------------------

push_force if {
	git_command == "push"
	some name in {"-f", "--force", "--mirror"}
	name in switches
}

# git push origin +main forces that ref
push_force if {
	git_command == "push"
	some argument in git_args
	startswith(argument, "+")
}

push_lease if {
	git_command == "push"
	some name in switches
	startswith(name, "--force-with-lease")
}

push_lease if {
	git_command == "push"
	"--force-if-includes" in switches
}

default_branches := {"main", "master"}

push_default_branch if {
	git_command == "push"
	some argument in git_args
	branch := split(argument, ":")[count(split(argument, ":")) - 1]
	trim_prefix(branch, "refs/heads/") in default_branches
}

push_deletes if {
	git_command == "push"
	some name in {"-d", "--delete", "--prune"}
	name in switches
}

push_deletes if {
	git_command == "push"
	some argument in git_args
	startswith(argument, ":")
}

decisions contains decision if {
	push_force
	decision := {
		"action": "deny",
		"reason": "Force pushing overwrites history others may have built on. Rebase onto the remote branch, or use --force-with-lease on your own branch and confirm it.",
	}
}

decisions contains decision if {
	push_lease
	decision := {
		"action": "ask",
		"reason": "git push --force-with-lease rewrites the remote branch. Confirm that the branch is yours.",
	}
}

decisions contains decision if {
	push_default_branch
	decision := {
		"action": "ask",
		"reason": "This pushes to main or master directly. Changes go through a branch and a pull request; confirm if this repository works differently.",
	}
}

decisions contains decision if {
	push_deletes
	decision := {
		"action": "ask",
		"reason": "This push deletes branches or tags on the remote. Confirm it.",
	}
}

decisions contains {"action": "allow"} if {
	git_command == "push"
	not push_force
	not push_lease
	not push_default_branch
	not push_deletes
}
